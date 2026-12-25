# -*- coding: utf-8 -*-
"""Integrations with Amazon web services. Used to start/stop instances.
"""
# Copyright 2019 Juca Crispim <juca@poraodojuca.net>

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

from aiobotocore.session import get_session

from toxiccommon.coordination import Lock
from toxiccore.utils import LoggerMixin
from . import settings

EC2_TIMEOUT = 300


class EC2Instance(LoggerMixin):
    """Performs operations on the ec2 api"""

    def __init__(self, instance_id, region):
        self.instance_id = instance_id
        self.region = region
        self.key_id = settings.AWS_ACCESS_KEY_ID
        self.key = settings.AWS_SECRET_ACCESS_KEY

    @property
    def lock(self):
        path = '/ec2-{}'.format(self.instance_id)
        return Lock(path)

    def _get_session(self):
        return get_session()

    def _get_client(self):
        session = self._get_session()
        client = session.create_client(
            'ec2', region_name=self.region, aws_secret_access_key=self.key,
            aws_access_key_id=self.key_id)
        return client

    async def _run_method(self, method_name, *args, **kwargs):

        async with self._get_client() as client:
            m = getattr(client, method_name)
            r = await m(*args, **kwargs)

        return r

    async def get_description(self):
        r = await self._run_method('describe_instances',
                                   InstanceIds=[self.instance_id])

        return r['Reservations'][0]['Instances'][0]

    async def get_status(self):
        d = await self.get_description()
        return d['State']['Name']

    async def is_running(self):
        status = await self.get_status()
        return status == 'running'

    async def is_stopped(self):
        status = await self.get_status()
        return status == 'stopped'

    async def _wait_for_status(self, status, timeout=EC2_TIMEOUT):
        self.log('waiting status {} for {}'.format(status, self.instance_id),
                 level='debug')
        i = 0
        while i < timeout:
            curr_status = await self.get_status()
            if status == curr_status:
                return True

            await asyncio.sleep(1)
            i += 1

        raise TimeoutError(
            'EC2Instance timed out waiting for status {} in {} seconds'.format(
                status, timeout))

    async def start(self):
        async with await self.lock.acquire_write(timeout=EC2_TIMEOUT):
            await self._run_method(
                'start_instances', InstanceIds=[self.instance_id])
            await self._wait_for_status('running')

    async def stop(self):
        async with await self.lock.acquire_write(timeout=EC2_TIMEOUT):
            await self._run_method(
                'stop_instances', InstanceIds=[self.instance_id])
            await self._wait_for_status('stopped')

    async def get_ip(self):
        d = await self.get_description()
        return d.get('PublicIpAddress')


class EC2ImageInstance(EC2Instance):
    """Creates an ec2 instance from an image and terminates it after use."""

    def __init__(self, region, image_id, instance_type=None, key_name=None,
                 security_group_ids=None, subnet_id=None, user_data=None,
                 iam_instance_profile=None, service_start_timeout=None,
                 instance_id=None):
        super().__init__(instance_id, region)
        self.image_id = image_id
        self.instance_type = instance_type
        self.key_name = key_name
        self.security_group_ids = security_group_ids
        self.subnet_id = subnet_id
        self.user_data = user_data
        self.iam_instance_profile = iam_instance_profile
        # not an aws parameter, how long the slave waits for the service
        self.service_start_timeout = service_start_timeout

    def _get_run_params(self):
        params = {'ImageId': self.image_id, 'MinCount': 1, 'MaxCount': 1}
        if self.instance_type:
            params['InstanceType'] = self.instance_type
        if self.key_name:
            params['KeyName'] = self.key_name
        if self.security_group_ids:
            params['SecurityGroupIds'] = self.security_group_ids
        if self.subnet_id:
            params['SubnetId'] = self.subnet_id
        if self.user_data:
            params['UserData'] = self.user_data
        if self.iam_instance_profile:
            params['IamInstanceProfile'] = {'Name': self.iam_instance_profile}
        return params

    async def _wait_for_ip(self, timeout=EC2_TIMEOUT):
        # the ip is not there right after the instance is running
        self.log('waiting ip for {}'.format(self.instance_id), level='debug')
        i = 0
        while i < timeout:
            d = await self.get_description()
            ip = d.get('PublicIpAddress')
            if ip:
                return ip

            await asyncio.sleep(1)
            i += 1

        raise TimeoutError(
            'EC2ImageInstance timed out waiting for ip in {} seconds'.format(
                timeout))

    async def create(self):
        r = await self._run_method('run_instances', **self._get_run_params())
        self.instance_id = r['Instances'][0]['InstanceId']
        await self._wait_for_status('running')
        await self._wait_for_ip()

    async def start(self):
        if self.instance_id:
            return
        await self.create()

    async def terminate(self):
        async with await self.lock.acquire_write(timeout=EC2_TIMEOUT):
            await self._run_method(
                'terminate_instances', InstanceIds=[self.instance_id])
            await self._wait_for_status('terminated')

    async def stop(self):
        await self.terminate()
