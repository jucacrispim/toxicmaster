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

    def test_step_output_routing_key(self):
        key = events.step_output_routing_key('some-id')
        self.assertEqual(key, 'repo.some-id.step_output_info')

    def test_user_routing_key(self):
        self.assertEqual(events.user_routing_key('some-id'), 'user.some-id.#')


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

        async def publish(body, routing_key, exchange=None):
            published.append((body['event_type'], routing_key))

        self.publisher.publish = publish
        self.publisher.expand = AsyncMock(
            side_effect=lambda event_type, sender, kw: {
                'event_type': event_type})
        task = asyncio.ensure_future(self.publisher._publish())
        try:
            self.publisher._make_receiver('build_started')('some-id')
            self.publisher._make_receiver('step_finished')('some-id')
            await asyncio.sleep(0.1)
        finally:
            task.cancel()

        self.assertEqual([p[0] for p in published],
                         ['build_started', 'step_finished'])
        self.assertEqual(published[0][1], 'repo.some-id.build_started')

    @async_test
    async def test_publish_step_output(self):
        published = []

        async def publish(body, routing_key, exchange=None):
            published.append((body, routing_key, exchange))

        self.publisher.publish = publish
        task = asyncio.ensure_future(self.publisher._publish())
        try:
            self.publisher._make_receiver(
                'step_output_arrived')('some-id',
                                       step_info={'uuid': '1',
                                                  'output': 'bla'})
            await asyncio.sleep(0.1)
        finally:
            task.cancel()

        body, routing_key, exchange = published[0]
        self.assertEqual(body['event_type'], 'step_output_info')
        self.assertEqual(body['uuid'], '1')
        self.assertEqual(routing_key, 'repo.some-id.step_output_info')
        self.assertEqual(exchange, events.step_output_exchange)

    @async_test
    async def test_publish_user_event(self):
        self.publisher.publish = AsyncMock()

        await self.publisher.publish_user_event('some-id', 'repo_added',
                                                {'id': 'repo-id'})

        body, routing_key = self.publisher.publish.call_args[0]
        self.assertEqual(body, {'id': 'repo-id', 'event_type': 'repo_added'})
        self.assertEqual(routing_key, 'user.some-id.#')

    @async_test
    async def test_publish_error_does_not_stop_the_task(self):
        self.publisher.expand = AsyncMock(
            side_effect=[ValueError('boom'),
                         {'event_type': 'step_finished'}])
        self.publisher.publish = AsyncMock()
        self.publisher.log = Mock()
        task = asyncio.ensure_future(self.publisher._publish())
        try:
            self.publisher._make_receiver('build_started')('some-id')
            self.publisher._make_receiver('step_finished')('some-id')
            await asyncio.sleep(0.1)
        finally:
            task.cancel()

        self.assertTrue(self.publisher.log.called)
        self.assertTrue(self.publisher.publish.called)

    @async_test
    async def test_publish_reconnects(self):
        self.publisher._send = AsyncMock(
            side_effect=[AmqpClosedConnection(), None])
        with patch.object(events.conn, 'reconnect', AsyncMock()) as reconn:
            await self.publisher.publish({'event_type': 'build_started'},
                                         'repo.1.build_started')

        self.assertTrue(reconn.called)
        self.assertEqual(self.publisher._send.call_count, 2)

    @async_test
    async def test_get_channel_reuses_the_open_one(self):
        channel = Mock()
        channel.is_open = True
        self.publisher.channel = channel

        got = await self.publisher._get_channel()
        self.assertEqual(got, channel)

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
            self.assertEqual(self.publisher._task, task)
        finally:
            self.publisher.stop()

    def test_stop_without_start(self):
        publisher = events.EventsPublisher()
        publisher.stop()
        self.assertIsNone(publisher._task)


@patch.object(build.BuildSet, 'notify', AsyncMock(
    spec=build.BuildSet.notify))
@patch.object(repository.Repository, 'schedule', Mock())
@patch.object(repository.Repository, '_notify_repo_creation', AsyncMock())
class DeclareStreamTest(TestCase):

    @async_test
    async def setUp(self):
        super().setUp()
        await events.declare()
        self.publisher = events.EventsPublisher()
        self.queues = []

    @async_test
    async def tearDown(self):
        for exchange, queue_name in self.queues:
            await exchange.queue_delete(queue_name)

    async def _consumer(self, exchange, queue_name):
        consumer = await exchange.consume_queue(queue_name, timeout=100)
        self.queues.append((exchange, queue_name))
        return consumer

    async def _fetch(self, consumer):
        return await consumer.fetch_message(cancel_on_timeout=False)

    @async_test
    async def test_declare_stream_gets_the_repo_events(self):
        stream = await events.declare_stream('user-1', ['repo-1'],
                                             with_output=False)
        self.assertEqual(stream['exchange'], 'toxicbuild.events')
        self.assertTrue(stream['queue'].startswith('ui-events-user-1-'))
        self.assertIsNone(stream['output_queue'])

        consumer = await self._consumer(events.events_exchange,
                                        stream['queue'])
        async with consumer:
            await self.publisher.publish(
                {'event_type': 'build_started'},
                events.event_routing_key('repo-1', 'build_started'))
            msg = await self._fetch(consumer)
            await msg.acknowledge()
            self.assertEqual(msg.body['event_type'], 'build_started')

    @async_test
    async def test_declare_stream_does_not_get_other_repos(self):
        stream = await events.declare_stream('user-2', ['repo-1'])
        consumer = await self._consumer(events.events_exchange,
                                        stream['queue'])
        async with consumer:
            await self.publisher.publish(
                {'event_type': 'build_started'},
                events.event_routing_key('repo-2', 'build_started'))
            with self.assertRaises(ConsumerTimeout):
                await self._fetch(consumer)

    @async_test
    async def test_declare_stream_gets_the_user_events(self):
        stream = await events.declare_stream('user-3', ['repo-1'])
        consumer = await self._consumer(events.events_exchange,
                                        stream['queue'])
        async with consumer:
            await self.publisher.publish_user_event('user-3', 'repo_added',
                                                    {'id': 'repo-1'})
            msg = await self._fetch(consumer)
            await msg.acknowledge()
            self.assertEqual(msg.body['event_type'], 'repo_added')

    @async_test
    async def test_declare_stream_with_output(self):
        stream = await events.declare_stream('user-4', ['repo-1'],
                                             with_output=True)
        self.assertEqual(stream['output_exchange'],
                         'toxicbuild.step-output')
        self.assertTrue(stream['output_queue'].startswith('ui-output-user-4-'))

        consumer = await self._consumer(events.step_output_exchange,
                                        stream['output_queue'])
        async with consumer:
            await self.publisher.publish(
                {'event_type': 'step_output_info', 'uuid': 'some-uuid'},
                events.step_output_routing_key('repo-1'),
                exchange=events.step_output_exchange)
            msg = await self._fetch(consumer)
            await msg.acknowledge()
            self.assertEqual(msg.body['uuid'], 'some-uuid')

    @async_test
    async def test_declare_declares_both_exchanges(self):

        class FakeExchange:
            def __init__(self):
                self.declared = False

            async def declare(self):
                self.declared = True

        fake_events = FakeExchange()
        fake_output = FakeExchange()
        with patch.object(events, 'events_exchange', fake_events), \
             patch.object(events, 'step_output_exchange', fake_output):
            await events.declare()

        self.assertTrue(fake_events.declared)
        self.assertTrue(fake_output.declared)
