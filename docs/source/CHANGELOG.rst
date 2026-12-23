Changelog
=========


* v0.13.2

  - Cancelled builds no longer stay in the slave ``enqueued_builds`` list.
    When a buildset was cancelled while it was being enqueued in a slave,
    its uuids stayed in the slave queue and ``queue_count`` never came back
    to zero.

* v0.13.1

  - Update toxiccore to 0.13.3

* v0.13.0

  - The ``stream`` action no longer keeps the hole connection open. It
    answers with the names of the queues to consume and closes. The client
    consumes them from the broker.
  - The stream queues carry the events of the repositories the user can
    read plus the ``repo_added`` and ``repo_status_changed`` events of that
    user. Permissions are resolved when the stream is requested.
  - ``step_output_info`` goes to the ``toxicbuild.step-output`` exchange. It
    arrives in chunks, so it does not share the channel per message of the
    other events.
  - The ``repo_added`` and ``repo_status_changed`` events left the
    ``toxicbuild.ui-notifications`` exchange. A repository created after a
    stream subscribes is not added to the open queue, the client sees it on
    the next subscription.

* v0.12.12

  - Serve the ui streams from the ``toxicbuild.events`` exchange. The events
    are expanded once per event, not once per open stream.
  - The stream now reopens its queue when the broker connection is lost.

* v0.12.11

  - Update mongomotor

* v0.12.10

  - Add ``SECRETS_*`` settings to the config template and replace the
    ``--notifications-token`` option of ``create`` with ``--secrets-token``
    (the notifications api token was unused).

* v0.12.9

  - Fix missing ``importlib.resources`` import that broke ``create`` on a
    fresh virtualenv

* v0.12.8

  - Print token with a stable marker

* v0.12.7

  - Fix slave running builds in case of failure starting instance

* v0.12.6

  - Update toxiccore

* v0.12.5

  - Update toxiccommon

* v0.12.4

  - Update mongomotor
  - Remove pkg_resources in favor of importlib

* v0.12.3

  - Fix build steps with status cancelled

* v0.12.2

  - Fix config template

* v0.12.1

  - Fix cancelation of running builds on on-demand slaves

* v0.12.0

  - Add support to cancel running builds

* v0.11.0

  - Add support to extra_indexes on python build plugin
  - Make secrets optional to start builds

* v0.10.0

  - First version on its own repo outside toxicuild
