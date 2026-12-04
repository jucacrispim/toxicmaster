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

"""Publishes the build events to the exchanges the ui streams consume.

The ui hole used to expand every event once per open stream. The expansion
is the same for every stream of a repository, so it happens here, once.

Step output goes to its own exchange: it arrives in chunks and would make
the channel per message of ``Exchange.publish`` a bottleneck.
"""

import asyncio
import json
from uuid import uuid4

from aioamqp.exceptions import AmqpClosedConnection
from toxiccommon.exchanges import conn
from toxiccommon.exchange import Exchange
from toxiccore.utils import LoggerMixin

from .repository import Repository
from .signals import (build_added, build_cancelled, build_finished,
                      build_preparing, build_started, buildset_added,
                      buildset_finished, buildset_started, step_finished,
                      step_output_arrived, step_started)

EVENTS_EXCHANGE_NAME = 'toxicbuild.events'
STEP_OUTPUT_EXCHANGE_NAME = 'toxicbuild.step-output'

STEP_OUTPUT_SIGNAL = 'step_output_arrived'
STEP_OUTPUT_EVENT_TYPE = 'step_output_info'

# the webui asks for ``step_output_info`` while the old stream protocol used
# the signal name. Both mean the same thing.
STEP_OUTPUT_NAMES = (STEP_OUTPUT_EVENT_TYPE, STEP_OUTPUT_SIGNAL)


SIGNALS = {'build_added': build_added,
           'build_cancelled': build_cancelled,
           'build_finished': build_finished,
           'build_preparing': build_preparing,
           'build_started': build_started,
           'buildset_added': buildset_added,
           'buildset_finished': buildset_finished,
           'buildset_started': buildset_started,
           'step_finished': step_finished,
           'step_started': step_started,
           STEP_OUTPUT_SIGNAL: step_output_arrived}


events_exchange = Exchange(EVENTS_EXCHANGE_NAME, connection=conn,
                           exchange_type='topic',
                           bind_publisher=False,
                           exclusive_consumer_queue=True)


step_output_exchange = Exchange(STEP_OUTPUT_EXCHANGE_NAME, connection=conn,
                                exchange_type='topic',
                                bind_publisher=False,
                                exclusive_consumer_queue=True)


async def declare():
    await events_exchange.declare()
    await step_output_exchange.declare()


def repo_routing_key(repo_id):
    """Returns the key that binds every event of a repository."""

    return 'repo.{}.#'.format(repo_id)


def event_routing_key(repo_id, event_type):
    """Returns the key used to publish one event of a repository."""

    return 'repo.{}.{}'.format(repo_id, event_type)


def step_output_routing_key(repo_id):
    """Returns the key used to publish the step output of a repository."""

    return 'repo.{}.{}'.format(repo_id, STEP_OUTPUT_EVENT_TYPE)


def user_routing_key(user_id):
    """Returns the key used to publish the events of one user."""

    return 'user.{}.#'.format(user_id)


async def declare_stream(user_id, repo_ids, with_output=True):
    """Declares the queues of one ui stream and binds them to the
    repositories the user can read.

    :param user_id: The id of the user that requested the stream.
    :param repo_ids: The ids of the repositories the stream receives.
    :param with_output: Should the stream receive the step output?

    The queues are durable and not exclusive: the master declares them and
    another process consumes them. ``x-expires`` is what cleans up after a
    closed browser.
    """

    await declare()
    args = {'x-expires': 60000, 'x-max-length': 1000,
            'x-overflow': 'drop-head'}

    queue = 'ui-events-{}-{}'.format(user_id, uuid4())
    await events_exchange.declare_queue(queue, durable=True, exclusive=False,
                                        auto_delete=False, arguments=args)

    output_queue = None
    if with_output:
        output_queue = 'ui-output-{}-{}'.format(user_id, uuid4())
        output_args = dict(args)
        output_args['x-max-length'] = 10000
        await step_output_exchange.declare_queue(
            output_queue, durable=True, exclusive=False, auto_delete=False,
            arguments=output_args)

    channel = await conn.protocol.channel()
    try:
        await _bind(channel, events_exchange.name, queue,
                    user_routing_key(user_id))
        for repo_id in repo_ids:
            await _bind(channel, events_exchange.name, queue,
                        repo_routing_key(repo_id))
            if output_queue:
                await _bind(channel, step_output_exchange.name, output_queue,
                            step_output_routing_key(repo_id))
    finally:
        await channel.close()

    return {'exchange': events_exchange.name, 'queue': queue,
            'output_exchange': step_output_exchange.name,
            'output_queue': output_queue}


async def _bind(channel, exchange_name, queue_name, routing_key):
    await channel.queue_bind(exchange_name=exchange_name,
                             queue_name=queue_name,
                             routing_key=routing_key)


class EventsPublisher(LoggerMixin):

    """Publishes the build signals to the events exchanges.

    The receivers run once for the whole process and only append to a
    queue. A single task drains it, so the messages are published in the
    order that the signals fired.
    """

    def __init__(self, exchange=None, output_exchange=None):
        self.exchange = exchange or events_exchange
        self.output_exchange = output_exchange or step_output_exchange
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
            try:
                if event_type == STEP_OUTPUT_SIGNAL:
                    await self._publish_step_output(sender, kw['step_info'])
                else:
                    body = await self.expand(event_type, sender, kw)
                    await self.publish(
                        body, event_routing_key(sender, event_type))
            except Exception as e:
                msg = 'Error publishing {} of {}: {}'.format(
                    event_type, sender, str(e))
                self.log(msg, level='error')

    async def _publish_step_output(self, repo_id, step_info):
        body = dict(step_info)
        body['event_type'] = STEP_OUTPUT_EVENT_TYPE
        await self.publish(body, step_output_routing_key(repo_id),
                           exchange=self.output_exchange)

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

    async def publish_user_event(self, user_id, event_type, body):
        """Publishes an event that belongs to a user, not to a repository.

        :param user_id: The id of the user that receives the event.
        :param event_type: The type of the event.
        :param body: The body of the message.
        """

        body = dict(body)
        body['event_type'] = event_type
        await self.publish(body, user_routing_key(user_id))

    async def publish(self, body, routing_key, exchange=None):
        """Publishes one message, reconnecting once if the connection is
        gone."""

        exchange = exchange or self.exchange
        try:
            await self._send(body, routing_key, exchange)
        except AmqpClosedConnection:
            self.log('Connection lost. Reconnecting', level='warning')
            self.channel = None
            await conn.reconnect()
            await self.exchange.declare()
            await self.output_exchange.declare()
            await self._send(body, routing_key, exchange)

    async def _send(self, body, routing_key, exchange):
        channel = await self._get_channel()
        await channel.publish(payload=json.dumps(body).encode(),
                              exchange_name=exchange.name,
                              routing_key=routing_key)

    async def _get_channel(self):
        if self.channel is not None and self.channel.is_open:
            return self.channel
        self.channel = await conn.protocol.channel()
        return self.channel


publisher = EventsPublisher()
