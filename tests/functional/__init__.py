# -*- coding: utf-8 -*-

import os
import socket
import sys
import time
from unittest import TestCase

from asyncamqp.exceptions import ConsumerTimeout
from toxiccommon import exchange as tcexchange
from toxiccore import BaseToxicClient
from toxiccore.utils import log
from toxicmaster import create_settings_and_connect
from toxicslave import create_settings
from toxicpoller import create_settings as create_settings_poller

from tests import TEST_DATA_DIR

SOURCE_DIR = os.path.join(TEST_DATA_DIR, '..')
REPO_DIR = os.path.join(TEST_DATA_DIR, 'repo')
OTHER_REPO_DIR = os.path.join(TEST_DATA_DIR, 'fork-repo')
SLAVE_ROOT_DIR = TEST_DATA_DIR
MASTER_ROOT_DIR = TEST_DATA_DIR
POLLER_ROOT_DIR = TEST_DATA_DIR
SECRETS_ROOT_DIR = TEST_DATA_DIR
PYVERSION = ''.join([str(n) for n in sys.version_info[:2]])

toxicmaster_conf = os.environ.get('TOXICMASTER_SETTINGS')
if not toxicmaster_conf:
    toxicmaster_conf = os.path.join(MASTER_ROOT_DIR, 'toxicmaster.conf')
    os.environ['TOXICMASTER_SETTINGS'] = toxicmaster_conf

toxicpoller_conf = os.environ.get('TOXICPOLLER_SETTINGS')
if not toxicpoller_conf:
    toxicpoller_conf = os.path.join(POLLER_ROOT_DIR, 'toxicpoller.conf')
    os.environ['TOXICPOLLER_SETTINGS'] = toxicpoller_conf

toxicslave_conf = os.environ.get('TOXICSLAVE_SETTINGS')
if not toxicslave_conf:
    toxicslave_conf = os.path.join(SLAVE_ROOT_DIR, 'toxicslave.conf')
    os.environ['TOXICSLAVE_SETTINGS'] = toxicslave_conf

create_settings()
create_settings_and_connect()
create_settings_poller()


def start_slave(sleep=0.5):
    """Starts an slave server in a new process for tests"""

    toxicslave_conf = os.environ.get('TOXICSLAVE_SETTINGS')
    pidfile = 'toxicslave{}.pid'.format(PYVERSION)
    toxicslave_cmd = 'toxicslave'
    cmd = ['export', 'PYTHONPATH="{}"'.format(SOURCE_DIR), '&&',
           toxicslave_cmd, 'start', SLAVE_ROOT_DIR, '--daemonize',
           '--pidfile', pidfile, '--loglevel', 'debug']

    if toxicslave_conf:
        cmd += ['-c', toxicslave_conf]

    os.system(' '.join(cmd))


def stop_slave():
    """Stops the test slave"""

    toxicslave_cmd = 'toxicslave'
    pidfile = 'toxicslave{}.pid'.format(PYVERSION)
    cmd = ['export', 'PYTHONPATH="{}"'.format(SOURCE_DIR), '&&',
           toxicslave_cmd, 'stop', SLAVE_ROOT_DIR,
           '--pidfile', pidfile, '--kill']

    os.system(' '.join(cmd))


def start_poller():
    toxicpoller_conf = os.environ.get('TOXICPOLLER_SETTINGS')
    pidfile = 'toxicpoller{}.pid'.format(PYVERSION)
    toxicpoller_cmd = 'toxicpoller'
    cmd = ['export', 'PYTHONPATH="{}"'.format(SOURCE_DIR), '&&',
           toxicpoller_cmd, 'start', POLLER_ROOT_DIR, '--daemonize',
           '--pidfile', pidfile, '--loglevel', 'debug']

    if toxicpoller_conf:
        cmd += ['-c', toxicpoller_conf]

    os.system(' '.join(cmd))


def stop_poller():
    toxicpoller_cmd = 'toxicpoller'
    pidfile = 'toxicpoller{}.pid'.format(PYVERSION)
    cmd = ['export', 'PYTHONPATH="{}"'.format(SOURCE_DIR), '&&',
           toxicpoller_cmd, 'stop', POLLER_ROOT_DIR,
           '--pidfile', pidfile, '--kill']

    os.system(' '.join(cmd))


def start_secrets():
    toxicsecrets_conf = os.environ.get('TOXICSECRETS_SETTINGS')
    pidfile = 'toxicsecrets{}.pid'.format(PYVERSION)
    toxicsecrets_cmd = 'toxicsecrets'
    cmd = ['export', 'PYTHONPATH="{}"'.format(SOURCE_DIR), '&&',
           toxicsecrets_cmd, 'start', SECRETS_ROOT_DIR, '--daemonize',
           '--pidfile', pidfile, '--loglevel', 'debug']

    if toxicsecrets_conf:
        cmd += ['-c', toxicsecrets_conf]

    os.system(' '.join(cmd))


def stop_secrets():
    toxicsecrets_cmd = 'toxicsecrets'
    pidfile = 'toxicsecrets{}.pid'.format(PYVERSION)
    cmd = ['export', 'PYTHONPATH="{}"'.format(SOURCE_DIR), '&&',
           toxicsecrets_cmd, 'stop', SECRETS_ROOT_DIR,
           '--pidfile', pidfile, '--kill']

    os.system(' '.join(cmd))


def wait_master_to_be_alive(root_dir):
    from toxicmaster import settings
    HOST = settings.HOLE_ADDR
    PORT = settings.HOLE_PORT
    alive = False
    limit = int(os.environ.get('FUNCTESTS_MASTER_START_TIMEOUT', 20))
    step = 0.5
    i = 0
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        while not alive and i < limit:
            try:
                s.connect((HOST, PORT))
                s.close()
            except Exception:
                alive = False
            else:
                alive = True
                break

            time.sleep(step)
            i += step

    if not alive:
        log(f'Master did not start at {HOST}: {PORT} in {limit} seconds',
            level='error')
        logfile = os.path.join(root_dir, 'toxicmaster.log')
        os.system(f'tail --lines 100 {logfile}')


def start_master(sleep=0.5):
    """Starts a master server in a new process for tests"""

    toxicmaster_conf = os.environ.get('TOXICMASTER_SETTINGS')

    toxicmaster_cmd = os.path.join(SOURCE_DIR, 'toxicmaster', 'cmds.py')
    pidfile = 'toxicmaster{}.pid'.format(PYVERSION)
    cmd = ['export', 'PYTHONPATH="{}"'.format(SOURCE_DIR), '&&', 'python',
           toxicmaster_cmd, 'start', MASTER_ROOT_DIR, '--daemonize',
           '--pidfile', pidfile, '--loglevel', 'debug']

    if toxicmaster_conf:
        cmd += ['-c', toxicmaster_conf]

    os.system(' '.join(cmd))

    wait_master_to_be_alive(MASTER_ROOT_DIR)


def stop_master():
    """Stops the master test server"""
    toxicmaster_cmd = os.path.join(SOURCE_DIR, 'toxicmaster', 'cmds.py')
    pidfile = 'toxicmaster{}.pid'.format(PYVERSION)

    cmd = ['export', 'PYTHONPATH="{}"'.format(SOURCE_DIR), '&&',
           'python', toxicmaster_cmd, 'stop', MASTER_ROOT_DIR,
           '--pidfile', pidfile, '--kill']

    os.system(' '.join(cmd))


def start_all():
    start_slave()
    start_poller()
    start_master()


def stop_all():
    stop_poller()
    stop_master()
    stop_slave()


class BaseFunctionalTest(TestCase):

    """An AsyncTestCase that starts a master and a slave process on
    setUpClass and stops it on tearDownClass"""

    @classmethod
    def start_slave(cls):
        start_slave()

    @classmethod
    def stop_slave(cls):
        stop_slave()

    @classmethod
    def start_master(cls):
        start_master()

    @classmethod
    def stop_master(cls):
        stop_master()

    @classmethod
    def start_poller(cls):
        start_poller()

    @classmethod
    def stop_poller(cls):
        stop_poller()

    @classmethod
    def start_secrets(cls):
        start_secrets()

    @classmethod
    def stop_secrets(cls):
        stop_secrets()

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.start_slave()
        cls.start_poller()
        cls.start_secrets()
        cls.start_master()
        time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls.stop_secrets()
        cls.stop_poller()
        cls.stop_master()
        cls.stop_slave()


STREAM_EVENT_TYPES = ['build_added', 'build_started', 'build_finished',
                      'step_started', 'step_finished', 'step_output_info',
                      'repo_added', 'buildset_started', 'buildset_finished']


class StreamConsumer:

    """Consumes the queues the master answers with on a stream request.

    :param stream_info: The dict the master sends back on ``stream``.
    """

    def __init__(self, stream_info):
        self.stream_info = stream_info
        self.connection = None
        self.consumers = []

    async def start(self):
        from toxicmaster import settings

        self.connection = tcexchange.AmqpConnection(
            **settings.RABBITMQ_CONNECTION)
        await self.connection.connect()
        pairs = ((self.stream_info['exchange'], self.stream_info['queue']),
                 (self.stream_info['output_exchange'],
                  self.stream_info['output_queue']))
        for exchange_name, queue_name in pairs:
            if not queue_name:
                continue
            exc = tcexchange.Exchange(exchange_name,
                                      connection=self.connection,
                                      exchange_type='topic')
            consumer = await exc.consume_queue(queue_name, timeout=100)
            self.consumers.append(consumer)
        return self

    async def get_response(self):
        while True:
            for consumer in self.consumers:
                try:
                    msg = await consumer.fetch_message(
                        cancel_on_timeout=False)
                except ConsumerTimeout:
                    continue
                await msg.acknowledge()
                return msg.body

    async def close(self):
        if self.connection:
            await self.connection.disconnect()
            self.connection = None


class DummyMasterHoleClient(BaseToxicClient):

    def __init__(self, user, *args, **kwargs):
        kwargs['use_ssl'] = True
        kwargs['validate_cert'] = False
        super().__init__(*args, **kwargs)
        self.user = user

    async def request2server(self, action, body):

        data = {'action': action, 'body': body,
                'user_id': str(self.user.id),
                'token': '123'}
        await self.write(data)
        response = await self.get_response()
        return response['body'][action]

    async def create_slave(self, slave_port):
        action = 'slave-add'
        body = {'slave_name': 'test-slave',
                'slave_host': 'localhost',
                'slave_port': slave_port,
                'slave_token': '123',
                'owner_id': str(self.user.id),
                'use_ssl': True,
                'validate_cert': False}
        resp = await self.request2server(action, body)
        return resp

    async def create_repo(self):
        action = 'repo-add'
        body = {'repo_name': 'test-repo', 'repo_url': REPO_DIR,
                'vcs_type': 'git', 'update_seconds': 1,
                'slaves': ['test-slave'],
                'owner_id': str(self.user.id)}

        resp = await self.request2server(action, body)

        return resp

    async def start_stream(self, event_types=None):
        """Asks the master for a stream and consumes its queues."""

        event_types = event_types or STREAM_EVENT_TYPES
        resp = await self.request2server('stream',
                                         {'event_types': event_types})
        consumer = StreamConsumer(resp)
        return await consumer.start()

    async def wait_clone(self):
        consumer = await self.start_stream()
        while True:
            body = await consumer.get_response()
            if body.get('event_type') == 'repo_status_changed':
                break
        await consumer.close()

    async def start_build(self, builder='builder-1'):

        action = 'repo-start-build'
        body = {'repo_name_or_id': 'toxic/test-repo',
                'branch': 'master'}
        if builder:
            body['builder_name_or_id'] = builder
        resp = await self.request2server(action, body)

        return resp

    async def wait_build_complete(self):
        consumer = await self.start_stream()

        # this ugly part here it to wait for the right message
        # If we don't use this we may read the wrong message and
        # the test will fail.
        while True:
            body = await consumer.get_response()
            if body.get('event_type') == 'build_finished':
                has_sleep = False
                for step in body['steps']:
                    if step['command'] == 'sleep 3':
                        has_sleep = True

                if not has_sleep:
                    break
        await consumer.close()
        return body
