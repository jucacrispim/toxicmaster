# -*- coding: utf-8 -*-

# Copyright 2026 Juca Crispim <juca@poraodojuca.net>

# This file is part of toxicbuild.

# toxicbuild is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

# toxicbuild is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.

# You should have received a copy of the GNU Affero General Public License
# along with toxicbuild. If not, see <http://www.gnu.org/licenses/>.

"""Sends the build events to the ``toxicbuild.events`` exchange and feeds
the ui streams from it.

The ui hole used to expand every event once per open stream. The expansion
is the same for every stream of a repository, so it happens here, once, and
the streams forward what they get.
"""

import asyncio
import json
from uuid import uuid4

from aioamqp.exceptions import AmqpClosedConnection
from asyncamqp.exceptions import ConsumerTimeout
from toxiccommon.exchanges import conn
from toxiccommon.exchange import Exchange
from toxiccore.utils import LoggerMixin

from .repository import Repository
from .signals import (build_added, build_cancelled, build_finished,
                      build_preparing, build_started, buildset_added,
                      buildset_finished, buildset_started, step_finished,
                      step_started)

EVENTS_EXCHANGE_NAME = 'toxicbuild.events'


SIGNALS = {'build_added': build_added,
           'build_cancelled': build_cancelled,
           'build_finished': build_finished,
           'build_preparing': build_preparing,
           'build_started': build_started,
           'buildset_added': buildset_added,
           'buildset_finished': buildset_finished,
           'buildset_started': buildset_started,
           'step_finished': step_finished,
           'step_started': step_started}


events_exchange = Exchange(EVENTS_EXCHANGE_NAME, connection=conn,
                           exchange_type='topic',
                           bind_publisher=False,
                           exclusive_consumer_queue=True)


subscriptions = set()
"""The streams listening to the exchange. No subscription means no
expansion: a master without ui clients does not pay for the queries."""


def repo_routing_key(repo_id):
    """Returns the key that binds every event of a repository."""

    return 'repo.{}.#'.format(repo_id)


def event_routing_key(repo_id, event_type):
    """Returns the key used to publish one event of a repository."""

    return 'repo.{}.{}'.format(repo_id, event_type)


async def declare():
    await events_exchange.declare()


class EventsPublisher(LoggerMixin):

    """Publishes the build signals to the events exchange.

    The receivers run once for the whole process and only append to a
    queue. A single task drains it, so the messages are published in the
    order that the signals fired.
    """

    def __init__(self, exchange=None):
        self.exchange = exchange or events_exchange
        self.queue = asyncio.Queue()
        self.channel = None
        self._task = None
        self._receivers = {}

    def start(self):
        """Connects the signals and starts the publishing task."""

        if self._task:
            return
        for event_type, signal in SIGNALS.items():
            receiver = self._make_receiver(event_type)
            self._receivers[event_type] = receiver
            signal.connect(receiver, weak=False)
        self._task = asyncio.ensure_future(self._publish())

    def stop(self):
        # disconnect(None) removes every receiver of the signal, so a second
        # stop would silence the streams that connected after us
        if not self._task:
            return
        for event_type, signal in SIGNALS.items():
            signal.disconnect(self._receivers.pop(event_type, None))
        self._task.cancel()
        self._task = None

    def _make_receiver(self, event_type):

        # sync on purpose. asyncblink wraps coroutine receivers in tasks,
        # which loses the order of the signals
        def receiver(sender, **kw):
            self.queue.put_nowait((event_type, sender, kw))

        return receiver

    async def _publish(self):
        while True:
            event_type, sender, kw = await self.queue.get()
            if not subscriptions:
                continue
            try:
                body = await self.expand(event_type, sender, kw)
                await self.publish(body, event_routing_key(sender, event_type))
            except Exception as e:
                msg = 'Error publishing {} of {}: {}'.format(
                    event_type, sender, str(e))
                self.log(msg, level='error')

    async def expand(self, event_type, sender, kw):
        """Returns the body of the message for a signal.

        :param event_type: The name of the event.
        :param sender: The id of the repository that fired the signal.
        :param kw: The named arguments the signal was sent with.
        """

        if 'buildset' in kw:
            body = kw['buildset'].to_dict(builds=True)
        else:
            body = await self._expand_build(sender, kw['build'],
                                            kw.get('step'))
        body['event_type'] = event_type
        return body

    async def _expand_build(self, repo_id, build, step):
        repo = await Repository.objects.get(id=repo_id)
        slave = await build.slave

        build_dict = build.to_dict()
        slave = slave.to_dict(id_as_str=True) if slave else {}
        repo = await repo.to_dict()
        buildset = await build.get_buildset()

        build_dict['slave'] = slave
        build_dict['repository'] = repo
        build_dict['buildset'] = buildset.to_dict()

        if step:
            step = step.to_dict()
            step['build'] = build_dict
            return step

        return build_dict

    async def publish(self, body, routing_key):
        """Publishes one message, reconnecting once if the connection is
        gone."""

        try:
            await self._send(body, routing_key)
        except AmqpClosedConnection:
            self.log('Connection lost. Reconnecting', level='warning')
            self.channel = None
            await conn.reconnect()
            await self.exchange.declare()
            await self._send(body, routing_key)

    async def _send(self, body, routing_key):
        channel = await self._get_channel()
        await channel.publish(payload=json.dumps(body).encode(),
                              exchange_name=self.exchange.name,
                              routing_key=routing_key)

    async def _get_channel(self):
        if self.channel is not None and self.channel.is_open:
            return self.channel
        self.channel = await conn.protocol.channel()
        return self.channel


class EventsSubscription(LoggerMixin):

    """A queue bound to the events of a set of repositories.

    One subscription per stream. The queue is exclusive and auto delete,
    so it goes away with the connection of its consumer.
    """

    def __init__(self, routing_keys, exchange=None):
        """:param routing_keys: The keys to bind the queue to the exchange.
        :param exchange: The exchange to consume from."""

        self.exchange = exchange or events_exchange
        self.routing_keys = list(routing_keys)
        self.queue_name = 'ui-events-{}'.format(uuid4())
        self.channel = None
        self.consumer = None

    async def start(self):
        """Opens the queue and binds it. Returns the subscription."""

        await self._open()
        subscriptions.add(self)
        return self

    async def _open(self):
        channel = await conn.protocol.channel()
        await channel.queue_declare(self.queue_name, exclusive=True,
                                    auto_delete=True)
        for key in self.routing_keys:
            await self._bind(key, channel)
        self.channel = channel
        self.consumer = await channel.basic_consume(
            queue_name=self.queue_name, no_ack=False, timeout=1000)

    async def _bind(self, routing_key, channel):
        await channel.queue_bind(queue_name=self.queue_name,
                                 exchange_name=self.exchange.name,
                                 routing_key=routing_key)

    async def bind(self, routing_key):
        """Starts receiving another routing key in this subscription."""

        if routing_key in self.routing_keys:
            return
        await self._bind(routing_key, self.channel)
        self.routing_keys.append(routing_key)

    async def consume(self, callback):
        """Calls ``callback`` with the body of each message."""

        while True:
            msg = await self.fetch()
            try:
                await callback(msg.body)
            finally:
                await msg.acknowledge()

    async def fetch(self):
        """Returns the next message, reopening the queue if the connection
        was lost."""

        while True:
            try:
                return await self.consumer.fetch_message(
                    cancel_on_timeout=False)
            except ConsumerTimeout:
                continue
            except AmqpClosedConnection:
                await self.reset()

    async def reset(self):
        """Reopens the queue after a lost connection."""

        self.log('Reopening {}'.format(self.queue_name), level='warning')
        try:
            await conn.reconnect()
        except Exception as e:
            self.log('Error reconnecting: {}'.format(str(e)), level='error')
        await self.exchange.declare()
        await self._open()

    async def close(self):
        subscriptions.discard(self)
        self.consumer = None
        if self.channel is not None and self.channel.is_open:
            await self.channel.close()
        self.channel = None


publisher = EventsPublisher()
