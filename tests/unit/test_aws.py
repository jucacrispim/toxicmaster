# -*- coding: utf-8 -*-
# Copyright 2019, 2023 Juca Crispim <juca@poraodojuca.net>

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

from unittest import TestCase
from unittest.mock import Mock, patch, AsyncMock, MagicMock

from toxicmaster import aws

from tests import async_test


class EC2InstanceTest(TestCase):

    @patch.object(aws, 'settings', Mock())
    def setUp(self):
        self.instance = aws.EC2Instance('some-id', 'a-region')

    @patch.object(aws, 'get_session', Mock())
    def test_get_session(self):
        self.instance._get_session()
        self.assertTrue(aws.get_session.called)

    def test_get_client(self):
        session = Mock()
        self.instance._get_session = Mock(return_value=session)

        self.instance._get_client()

        self.assertTrue(session.create_client.called)

    @async_test
    async def test_get_description(self):
        client = AsyncMock()
        client.describe_instances.return_value = {
            'Reservations': [{'Instances': [{'some': 'value'}]}]}

        self.instance._get_client = MagicMock()
        self.instance._get_client.return_value.__aenter__.return_value = client

        r = await self.instance.get_description()

        self.assertEqual(r['some'], 'value')

    @async_test
    async def test_get_status(self):
        self.instance.get_description = AsyncMock(
            return_value={'State': {'Name': 'running'}})

        status = await self.instance.get_status()

        self.assertEqual(status, 'running')

    @async_test
    async def test_is_running(self):
        self.instance.get_status = AsyncMock(return_value='running')

        r = await self.instance.is_running()

        self.assertTrue(r)

    @async_test
    async def test_is_stopped(self):
        self.instance.get_status = AsyncMock(return_value='running')

        r = await self.instance.is_stopped()

        self.assertFalse(r)

    @async_test
    async def test_wait_for_status_ok(self):
        self.instance.get_status = AsyncMock(return_value='running')
        r = await self.instance._wait_for_status('running')

        self.assertTrue(r)

    @patch.object(aws.asyncio, 'sleep', AsyncMock())
    @async_test
    async def test_wait_for_status_timeout(self):
        self.instance.get_status = AsyncMock(return_value='running')
        with self.assertRaises(TimeoutError):
            await self.instance._wait_for_status('stopped')

    @patch.object(aws.Lock, 'acquire_write', AsyncMock(
        spec=aws.Lock.acquire_write, return_value=AsyncMock()))
    @async_test
    async def test_start(self):
        self.instance._run_method = AsyncMock()
        self.instance._wait_for_status = AsyncMock()
        await self.instance.start()

        expected_call_args = (
            ('start_instances',), {'InstanceIds': [self.instance.instance_id]})

        called_args = self.instance._run_method.call_args

        self.assertEqual(expected_call_args, called_args)

        self.assertEqual(self.instance._wait_for_status.call_args[0][0],
                         'running')

    @patch.object(aws.Lock, 'acquire_write', AsyncMock(
        spec=aws.Lock.acquire_write, return_value=AsyncMock()))
    @async_test
    async def test_stop(self):
        self.instance._run_method = AsyncMock()
        self.instance._wait_for_status = AsyncMock()
        await self.instance.stop()

        expected_call_args = (
            ('stop_instances',), {'InstanceIds': [self.instance.instance_id]})

        called_args = self.instance._run_method.call_args

        self.assertEqual(expected_call_args, called_args)

        self.assertEqual(self.instance._wait_for_status.call_args[0][0],
                         'stopped')

    @async_test
    async def test_get_ip(self):
        self.instance.get_description = AsyncMock(
            return_value={'PublicIpAddress': '192.168.0.1'})

        ip = await self.instance.get_ip()

        self.assertEqual(ip, '192.168.0.1')


class EC2ImageInstanceTest(TestCase):

    @patch.object(aws, 'settings', Mock())
    def setUp(self):
        self.instance = aws.EC2ImageInstance(
            'a-region', 'ami-123', instance_type='t2.micro',
            key_name='a-key', security_group_ids=['sg-1'],
            subnet_id='subnet-1', user_data='some data',
            iam_instance_profile='a-profile')

    def test_get_run_params(self):
        expected = {'ImageId': 'ami-123', 'MinCount': 1, 'MaxCount': 1,
                    'InstanceType': 't2.micro', 'KeyName': 'a-key',
                    'SecurityGroupIds': ['sg-1'], 'SubnetId': 'subnet-1',
                    'UserData': 'some data',
                    'IamInstanceProfile': {'Name': 'a-profile'}}
        self.assertEqual(self.instance._get_run_params(), expected)

    @patch.object(aws, 'settings', Mock())
    def test_get_run_params_only_image(self):
        instance = aws.EC2ImageInstance('a-region', 'ami-123')
        expected = {'ImageId': 'ami-123', 'MinCount': 1, 'MaxCount': 1}
        self.assertEqual(instance._get_run_params(), expected)

    @async_test
    async def test_wait_for_ip(self):
        self.instance.get_description = AsyncMock(
            return_value={'PublicIpAddress': '192.168.0.1'})
        ip = await self.instance._wait_for_ip()
        self.assertEqual(ip, '192.168.0.1')

    @patch.object(aws.asyncio, 'sleep', AsyncMock())
    @async_test
    async def test_wait_for_ip_timeout(self):
        self.instance.get_description = AsyncMock(return_value={})
        with self.assertRaises(TimeoutError):
            await self.instance._wait_for_ip(timeout=1)

    @async_test
    async def test_create(self):
        self.instance._run_method = AsyncMock(
            return_value={'Instances': [{'InstanceId': 'i-123'}]})
        self.instance._wait_for_status = AsyncMock()
        self.instance._wait_for_ip = AsyncMock()
        await self.instance.create()

        self.assertEqual(self.instance.instance_id, 'i-123')
        expected = (('run_instances',), self.instance._get_run_params())
        self.assertEqual(self.instance._run_method.call_args, expected)
        self.assertEqual(self.instance._wait_for_status.call_args[0][0],
                         'running')
        self.assertTrue(self.instance._wait_for_ip.called)

    @async_test
    async def test_start_creates_instance(self):
        self.instance.create = AsyncMock()
        await self.instance.start()
        self.assertTrue(self.instance.create.called)

    @async_test
    async def test_start_already_created(self):
        self.instance.instance_id = 'i-123'
        self.instance.create = AsyncMock()
        await self.instance.start()
        self.assertFalse(self.instance.create.called)

    @patch.object(aws.Lock, 'acquire_write', AsyncMock(
        spec=aws.Lock.acquire_write, return_value=AsyncMock()))
    @async_test
    async def test_terminate(self):
        self.instance.instance_id = 'i-123'
        self.instance._run_method = AsyncMock()
        self.instance._wait_for_status = AsyncMock()
        await self.instance.terminate()

        expected = (('terminate_instances',), {'InstanceIds': ['i-123']})
        self.assertEqual(self.instance._run_method.call_args, expected)
        self.assertEqual(self.instance._wait_for_status.call_args[0][0],
                         'terminated')

    @patch.object(aws.EC2ImageInstance, 'terminate', AsyncMock())
    @async_test
    async def test_stop_terminates(self):
        await self.instance.stop()
        self.assertTrue(aws.EC2ImageInstance.terminate.called)
