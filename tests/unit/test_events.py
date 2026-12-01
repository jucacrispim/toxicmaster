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

import asyncio
from datetime import datetime
from unittest import TestCase
from unittest.mock import AsyncMock, Mock, patch

from aioamqp.exceptions import AmqpClosedConnection
from asyncamqp.exceptions import ConsumerTimeout
from toxicmaster import build, events, repository, slave
from toxicmaster.users import User
from tests import async_test


class RoutingKeyTest(TestCase):

    def test_repo_routing_key(self):
        self.assertEqual(events.repo_routing_key('some-id'), 'repo.some-id.#')

    def test_event_routing_key(self):
        key = events.event_routing_key('some-id', 'build_started')
        self.assertEqual(key, 'repo.some-id.build_started')


@patch.object(build.BuildSet, 'notify', AsyncMock(
    spec=build.BuildSet.notify))
@patch.object(repository.Repository, 'schedule', Mock())
@patch.object(repository.Repository, '_notify_repo_creation', AsyncMock())
class EventsPublisherTest(TestCase):

    @async_test
    async def setUp(self):
        super().setUp()
        self.owner = User(email='events@a.com', password='asdf')
        await self.owner.save()
        self.publisher = events.EventsPublisher()

    @async_test
    async def tearDown(self):
        await build.BuildSet.drop_collection()
        await build.Builder.drop_collection()
        await slave.Slave.drop_collection()
        await repository.Repository.drop_collection()
        await User.drop_collection()

    async def _get_repo(self):
        return await repository.Repository.create(name='name',
                                                  url='git@git.nada',
                                                  owner=self.owner,
                                                  update_seconds=300,
                                                  vcs_type='git')

    async def _get_build(self, repo):
        testslave = await slave.Slave.create(name='name', host='localhost',
                                             owner=self.owner, port=1234,
                                             token='123')
        builder = await build.Builder.create(name='b1', repository=repo)
        return build.Build(repository=repo, slave=testslave, branch='master',
                           named_tree='master', builder=builder,
                           status='running')

    async def _get_buildset(self, repo, build_inst):
        rev = repository.RepositoryRevision(repository=repo, commit='asdf',
                                            branch='master', author='eu',
                                            title='some',
                                            commit_date=datetime.now())
        await rev.save()
        buildset = await build.BuildSet.create(repo, rev)
        buildset.builds.append(build_inst)
        await buildset.save()
        return buildset

    def test_receiver_puts_to_the_queue(self):
        receiver = self.publisher._make_receiver('build_started')
        receiver('some-id', build='a build')
        event_type, sender, kw = self.publisher.queue.get_nowait()
        self.assertEqual(event_type, 'build_started')
        self.assertEqual(sender, 'some-id')
        self.assertEqual(kw['build'], 'a build')

    @async_test
    async def test_expand_build(self):
        repo = await self._get_repo()
        build_inst = await self._get_build(repo)
        await self._get_buildset(repo, build_inst)

        body = await self.publisher.expand('build_started', str(repo.id),
                                           {'build': build_inst})
        self.assertEqual(body['event_type'], 'build_started')
        self.assertIn('steps', body)
        self.assertIn('buildset', body)
        self.assertIsInstance(body['slave']['id'], str)
        self.assertIsInstance(body['repository']['id'], str)

    @async_test
    async def test_expand_step(self):
        repo = await self._get_repo()
        build_inst = await self._get_build(repo)
        await self._get_buildset(repo, build_inst)
        step = build.BuildStep(repository=repo, name='s1', command='ls',
                               status='running', output='', index=0)
        build_inst.steps.append(step)

        body = await self.publisher.expand('step_started', str(repo.id),
                                           {'build': build_inst,
                                            'step': step})
        self.assertEqual(body['event_type'], 'step_started')
        self.assertIn('build', body)

    @async_test
    async def test_expand_buildset(self):
        repo = await self._get_repo()
        build_inst = await self._get_build(repo)
        buildset = await self._get_buildset(repo, build_inst)

        body = await self.publisher.expand('buildset_added', str(repo.id),
                                           {'buildset': buildset})
        self.assertEqual(body['event_type'], 'buildset_added')
        self.assertEqual(body['repository']['id'], str(repo.id))

    @async_test
    async def test_publish_in_order(self):
        published = []

        async def publish(body, routing_key):
            published.append((body['event_type'], routing_key))

        self.publisher.publish = publish
        self.publisher.expand = AsyncMock(
            side_effect=lambda event_type, sender, kw: {
                'event_type': event_type})
        events.subscriptions.add(self.publisher)
        task = asyncio.ensure_future(self.publisher._publish())
        try:
            self.publisher._make_receiver('build_started')('some-id')
            self.publisher._make_receiver('step_finished')('some-id')
            await asyncio.sleep(0.1)
        finally:
            task.cancel()
            events.subscriptions.discard(self.publisher)

        self.assertEqual([p[0] for p in published],
                         ['build_started', 'step_finished'])
        self.assertEqual(published[0][1], 'repo.some-id.build_started')

    @async_test
    async def test_no_subscriptions_no_expand(self):
        self.publisher.expand = AsyncMock()
        task = asyncio.ensure_future(self.publisher._publish())
        self.publisher._make_receiver('build_started')('some-id')
        await asyncio.sleep(0.1)
        task.cancel()
        self.assertFalse(self.publisher.expand.called)

    @async_test
    async def test_start_connects_the_signals(self):
        self.publisher.start()
        try:
            receiver = self.publisher._receivers['build_started']
            self.assertIn(receiver,
                          events.SIGNALS['build_started'].receivers.values())
        finally:
            self.publisher.stop()
        self.assertNotIn(receiver,
                         events.SIGNALS['build_started'].receivers.values())

    @async_test
    async def test_start_twice_keeps_one_task(self):
        self.publisher.start()
        try:
            task = self.publisher._task
            self.publisher.start()
            self.assertIs(self.publisher._task, task)
        finally:
            self.publisher.stop()

    def test_stop_without_start(self):
        with patch.object(events.SIGNALS['build_started'],
                          'disconnect') as disconnect:
            self.publisher.stop()
        self.assertFalse(disconnect.called)

    @async_test
    async def test_publish_logs_errors_and_keeps_going(self):
        self.publisher.expand = AsyncMock(side_effect=Exception('some error'))
        self.publisher.log = Mock()
        events.subscriptions.add(self.publisher)
        task = asyncio.ensure_future(self.publisher._publish())
        try:
            self.publisher._make_receiver('build_started')('some-id')
            await asyncio.sleep(0.1)
        finally:
            task.cancel()
            events.subscriptions.discard(self.publisher)

        self.assertTrue(self.publisher.log.called)
        error_msg = self.publisher.log.call_args[0][0]
        self.assertIn('some error', error_msg)

    @async_test
    async def test_publish_reconnects(self):
        self.publisher._send = AsyncMock(
            side_effect=[AmqpClosedConnection(), None])
        with patch.object(events.conn, 'reconnect', AsyncMock()), \
             patch.object(events.events_exchange, 'declare', AsyncMock()):
            await self.publisher.publish({'event_type': 'x'}, 'repo.1.x')

        self.assertEqual(self.publisher._send.call_count, 2)
        self.assertIsNone(self.publisher.channel)


class EventsSubscriptionTest(TestCase):

    @async_test
    async def setUp(self):
        super().setUp()
        await events.declare()

    def _get_subscription(self):
        sub = events.EventsSubscription([events.repo_routing_key('some-id')])
        sub.channel = Mock(is_open=True)
        sub.consumer = AsyncMock()
        return sub

    @async_test
    async def test_consume(self):
        sub = await events.EventsSubscription(
            [events.repo_routing_key('some-id')]).start()
        try:
            self.assertIn(sub, events.subscriptions)
            publisher = events.EventsPublisher()
            await publisher.publish(
                {'event_type': 'build_started'},
                events.event_routing_key('some-id', 'build_started'))

            msg = await sub.fetch()
            await msg.acknowledge()
            self.assertEqual(msg.body['event_type'], 'build_started')

            await sub.bind(events.repo_routing_key('other-id'))
            self.assertIn(events.repo_routing_key('other-id'),
                          sub.routing_keys)
            await publisher.publish(
                {'event_type': 'step_started'},
                events.event_routing_key('other-id', 'step_started'))

            msg = await sub.fetch()
            await msg.acknowledge()
            self.assertEqual(msg.body['event_type'], 'step_started')
        finally:
            await sub.close()
        self.assertNotIn(sub, events.subscriptions)

    @async_test
    async def test_bind_already_bound_key(self):
        sub = self._get_subscription()
        sub._bind = AsyncMock()
        await sub.bind(events.repo_routing_key('some-id'))
        self.assertFalse(sub._bind.called)

    @async_test
    async def test_consume_calls_back_and_acks(self):
        sub = self._get_subscription()
        msg = AsyncMock()
        msg.body = {'event_type': 'build_started'}
        sub.fetch = AsyncMock(side_effect=[msg, RuntimeError('stop')])
        received = []

        async def callback(body):
            received.append(body)

        with self.assertRaises(RuntimeError):
            await sub.consume(callback)

        self.assertEqual(received, [{'event_type': 'build_started'}])
        self.assertTrue(msg.acknowledge.called)

    @async_test
    async def test_fetch_skips_timeouts(self):
        sub = self._get_subscription()
        msg = Mock()
        sub.consumer.fetch_message = AsyncMock(
            side_effect=[ConsumerTimeout('no message'), msg])
        self.assertIs(await sub.fetch(), msg)

    @async_test
    async def test_fetch_resets_closed_connection(self):
        sub = self._get_subscription()
        msg = Mock()
        sub.consumer.fetch_message = AsyncMock(
            side_effect=[AmqpClosedConnection(), msg])
        sub.reset = AsyncMock()
        self.assertIs(await sub.fetch(), msg)
        self.assertTrue(sub.reset.called)

    @async_test
    async def test_reset(self):
        sub = self._get_subscription()
        sub._open = AsyncMock()
        with patch.object(events.conn, 'reconnect', AsyncMock()), \
             patch.object(events.events_exchange, 'declare', AsyncMock()):
            await sub.reset()
        self.assertTrue(sub._open.called)

    @async_test
    async def test_reset_reconnect_error(self):
        sub = self._get_subscription()
        sub._open = AsyncMock()
        sub.log = Mock()
        with patch.object(events.conn, 'reconnect', AsyncMock(
                side_effect=Exception('no broker'))), \
             patch.object(events.events_exchange, 'declare', AsyncMock()):
            await sub.reset()
        self.assertTrue(sub.log.called)
        self.assertTrue(sub._open.called)

    @async_test
    async def test_close_closed_channel(self):
        sub = events.EventsSubscription([events.repo_routing_key('some-id')])
        channel = Mock(is_open=False)
        sub.channel = channel
        events.subscriptions.add(sub)
        await sub.close()
        self.assertNotIn(sub, events.subscriptions)
        self.assertFalse(channel.close.called)

    @async_test
    async def test_close_without_channel(self):
        sub = events.EventsSubscription([events.repo_routing_key('some-id')])
        events.subscriptions.add(sub)
        await sub.close()
        self.assertNotIn(sub, events.subscriptions)
