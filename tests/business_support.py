"""Shared fixture setup for the business transaction tests."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import workflow
from service.errors import ServiceError


class RoutedCase(unittest.TestCase):
    key = "SOURCE-71"
    other = "SOURCE-92"
    day = "2026-10-09"

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "state.sqlite3"
        self.spec = json.loads(Path("fixtures/contract-examples.json").read_text())
        self.app = Application(self.path, workflow.configure, workflow.ACTIONS, workflow.REPLAY_ACTIONS)

    def call(self, index, data=None, request_id=None):
        name = self.spec["actions"][index]
        return self.app.dispatch(name, {} if data is None else data, request_id)[0]

    def rejects(self, status, index, data=None):
        with self.assertRaises(ServiceError) as error:
            self.call(index, data)
        self.assertEqual(error.exception.status, status)
        return error.exception.code

    def set_policy(self, settings=None, version="v1", begins="2026-10-01", channel="primary"):
        if settings is None:
            settings = self.spec["settings"]
        self.call(0, {"channel": channel, "version": version, "settings": settings})
        return self.call(1, {"channel": channel, "version": version, "starts": begins})

    def submit(self, revision=1, key=None, record=None, active=True, channel="primary"):
        if key is None:
            key = self.key
        if record is None:
            record = self.spec["record"]
        return self.call(5, {"key": key, "revision": revision, "data": record,
                             "active": active, "channel": channel})

    def approve(self, version=1, key=None, config=None, begins="2026-10-02", channel="primary"):
        if key is None:
            key = self.key
        if config is None:
            config = self.spec["control"]
        return self.call(9, {"key": key, "version": version, "config": config,
                             "starts": begins, "channel": channel})

    def populate(self):
        self.set_policy()
        self.submit()
        self.approve()

    def query(self, **extra):
        return {"day": self.day, "criteria": self.spec["criteria"]} | extra

    def issue(self, **extra):
        data = self.query(key=self.key, client="operator", client_ref="request-001")
        return self.call(16, data | self.spec["delivery_option"] | extra)
