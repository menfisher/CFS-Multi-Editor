"""Groups left one card short must be retried, refreshed, or parked, never looped forever."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app import db
from app.services import push_worker, roster_group_check as rgc

OWNER = "owner@example.com"
RECIPIENT = "emmy@example.com"
RESOURCE = "contactGroups/g1"
SHARE_ID = "share-1"


def _group(**overrides) -> dict:
    group = {
        "owner": OWNER,
        "resourceName": RESOURCE,
        "shareId": SHARE_ID,
        "name": "MS North - Corinth (Shared)",
        "recipientEmail": RECIPIENT,
        "status": "Shared",
        "importPhase": "done",
        "memberCount": 10,
        "actualCount": 9,
        "importCursor": 9,
    }
    group.update(overrides)
    return group


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._prev = db._active_database_path
        db._active_database_path = Path(self._tmpdir.name) / "test.db"
        db.init_db()

    def tearDown(self) -> None:
        db._active_database_path = self._prev
        self._tmpdir.cleanup()

    def _save(self, group: dict) -> None:
        db.save_app_data(RECIPIENT, {"sharedGroups": [group]})

    def _load(self) -> dict:
        return db.get_app_data(RECIPIENT)["sharedGroups"][0]


class TransientErrorTests(_Base):
    def test_timeout_and_ssl_errors_are_retryable(self) -> None:
        for text in (
            "Error: The read operation timed out",
            "Error: [SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol",
        ):
            with patch.object(push_worker, "_jobs_say_owner_group_gone", return_value=False):
                self.assertTrue(
                    push_worker._group_needs_import_job(_group(status=text), RECIPIENT), text
                )

    def test_real_errors_are_not_retried(self) -> None:
        group = _group(status="Error: Requested entity was not found")
        self.assertFalse(push_worker._group_needs_import_job(group, RECIPIENT))

    def test_retries_stop_after_the_cap(self) -> None:
        group = _group(
            status="Error: The read operation timed out",
            transientErrorRetries=push_worker.MAX_TRANSIENT_ERROR_RETRIES,
        )
        self.assertFalse(push_worker._group_needs_import_job(group, RECIPIENT))

    def test_prepare_clears_the_error_and_counts_the_retry(self) -> None:
        self._save(_group(status="Error: The read operation timed out"))
        with patch.object(push_worker, "SNAPSHOT_REFRESH_COOLDOWN_SECONDS", 10**9):
            push_worker._prepare_group_for_retry(RECIPIENT, OWNER, RESOURCE)
        saved = self._load()
        self.assertEqual(saved["status"], "Shared")
        self.assertEqual(saved["transientErrorRetries"], 1)


class ParkedGroupTests(_Base):
    def test_parked_short_group_does_not_need_a_job(self) -> None:
        group = _group(importParkedAt=time.time(), importParkedActual=9)
        self.assertFalse(push_worker._group_needs_import_job(group, RECIPIENT))

    def test_parked_group_is_retried_after_the_wait(self) -> None:
        group = _group(
            importParkedAt=time.time() - push_worker.PARKED_RETRY_SECONDS - 5,
            importParkedActual=9,
        )
        self.assertTrue(push_worker._group_needs_import_job(group, RECIPIENT))

    def test_parked_group_reopens_when_the_count_changes(self) -> None:
        group = _group(actualCount=8, importParkedAt=time.time(), importParkedActual=9)
        self.assertTrue(push_worker._group_needs_import_job(group, RECIPIENT))

    def test_no_progress_runs_park_the_group(self) -> None:
        self._save(_group(snapshotRefreshedAt=time.time()))
        results = [
            push_worker._prepare_group_for_retry(RECIPIENT, OWNER, RESOURCE)
            for _ in range(push_worker.MAX_NO_PROGRESS_RUNS + 1)
        ]
        self.assertEqual(results[:-1], [""] * push_worker.MAX_NO_PROGRESS_RUNS)
        self.assertEqual(results[-1], "parked")
        self.assertFalse(push_worker._group_needs_import_job(self._load(), RECIPIENT))

    def test_first_import_still_working_is_never_parked(self) -> None:
        self._save(
            _group(status="Importing (9/10)", importPhase="contacts", snapshotRefreshedAt=time.time())
        )
        for _ in range(push_worker.MAX_NO_PROGRESS_RUNS + 3):
            self.assertEqual(push_worker._prepare_group_for_retry(RECIPIENT, OWNER, RESOURCE), "")

    def test_in_progress_park_stops_scheduler_from_requeueing(self) -> None:
        group = _group(
            status="Photos (3/20)",
            importPhase="photos",
            importParkedAt=time.time(),
            importParkedActual=9,
        )
        self.assertFalse(push_worker._group_needs_import_job(group, RECIPIENT))
        self._save(group)
        push_worker._resume_orphaned_imports()
        self.assertFalse(db.has_active_push_job(OWNER, RESOURCE, RECIPIENT))

    def test_in_progress_work_without_progress_parks_the_group(self) -> None:
        self._save(
            _group(status="Photos (3/20)", importPhase="photos", photoDoneCount=3)
        )
        self.assertEqual(
            push_worker._note_import_work(RECIPIENT, OWNER, RESOURCE, 200),
            "progress",
        )
        self.assertEqual(
            push_worker._note_import_work(RECIPIENT, OWNER, RESOURCE, 200),
            "",
        )
        self.assertEqual(
            push_worker._note_import_work(RECIPIENT, OWNER, RESOURCE, 400),
            "parked",
        )
        saved = self._load()
        self.assertFalse(push_worker._group_needs_import_job(saved, RECIPIENT))
        self.assertGreater(float(saved.get("importParkedAt") or 0), 0)
        self.assertTrue(str(saved.get("status") or "").startswith("Paused"))
        self.assertIn("Retry", str(saved.get("status") or ""))

    def test_in_progress_work_resets_when_the_counter_moves(self) -> None:
        self._save(
            _group(status="Photos (3/20)", importPhase="photos", photoDoneCount=3)
        )
        push_worker._note_import_work(RECIPIENT, OWNER, RESOURCE, 200)
        push_worker._note_import_work(RECIPIENT, OWNER, RESOURCE, 200)
        data = db.get_app_data(RECIPIENT) or {}
        data["sharedGroups"][0]["photoDoneCount"] = 8
        db.save_app_data(RECIPIENT, data)
        self.assertEqual(
            push_worker._note_import_work(RECIPIENT, OWNER, RESOURCE, 200),
            "progress",
        )
        self.assertEqual(self._load().get("noProgressWorkSeconds") or 0, 0)
        self.assertTrue(push_worker._group_needs_import_job(self._load(), RECIPIENT))

    def test_watchdog_max_strikes_parks_the_group(self) -> None:
        self._save(_group(status="Photos (3/20)", importPhase="photos", photoDoneCount=3))
        job_id = db.enqueue_push_job(
            owner=OWNER,
            resource_name=RESOURCE,
            recipient_email=RECIPIENT,
            job_type="full_group",
            payload={},
        )
        db.update_push_job(job_id, touch=True)
        push_worker._watchdog_strikes[job_id] = push_worker.MAX_WATCHDOG_STRIKES - 1
        thread = Mock()
        thread.is_alive.return_value = True
        with patch.object(push_worker, "_job_is_stalled", return_value=True):
            result = push_worker._abandon_watchdog_job(job_id, thread, work_seconds=1)
        push_worker._watchdog_strikes.pop(job_id, None)
        push_worker._abandoned_jobs.pop(job_id, None)
        self.assertEqual(result["reason"], "watchdog_timeout")
        self.assertEqual(db.get_push_job(job_id)["status"], "error")
        saved = self._load()
        self.assertFalse(push_worker._group_needs_import_job(saved, RECIPIENT))
        self.assertTrue(str(saved.get("status") or "").startswith("Paused"))

    def test_retry_clears_an_in_progress_park(self) -> None:
        from app.services import app_data as app_data_svc

        self._save(
            _group(
                status="Photos (3/20)",
                importPhase="photos",
                importParkedAt=time.time(),
                importParkedActual=9,
            )
        )
        with patch.object(app_data_svc, "recipient_credentials", return_value=object()), patch(
            "app.services.recipient_import.apply_missing_photo_backfill",
            return_value=False,
        ), patch(
            "app.services.recipient_import.get_recipient_shared_groups",
            return_value={"sharedGroups": []},
        ), patch(
            "app.services.push_worker.enqueue_full_group_push", return_value=1
        ):
            app_data_svc.retry_share_push(RECIPIENT, OWNER, RESOURCE)
        saved = self._load()
        self.assertNotIn("importParkedAt", saved)

    def test_parked_job_closes_instead_of_requeueing(self) -> None:
        self._save(_group(importParkedAt=time.time(), importParkedActual=9))
        job_id = db.enqueue_push_job(
            owner=OWNER,
            resource_name=RESOURCE,
            recipient_email=RECIPIENT,
            job_type="full_group",
            payload={"resume": True},
        )
        with patch.object(push_worker, "_group_needs_import_job", return_value=True), patch.object(
            push_worker, "recipient_credentials", return_value=object()
        ), patch.object(push_worker, "_prepare_group_for_retry", return_value="parked"):
            claimed = db.claim_push_jobs(1)
            result = push_worker._run_full_group_job(claimed[0])
        self.assertEqual(result["reason"], "no_progress_parked")
        self.assertEqual(db.get_push_job(job_id)["status"], "done")


class SnapshotRefreshTests(_Base):
    def test_short_snapshot_is_refreshed_and_count_updated(self) -> None:
        self._save(_group())
        db.write_shared_contacts(
            SHARE_ID, OWNER, "g", RESOURCE, [{"resourceName": f"people/c{i}"} for i in range(9)]
        )
        with patch(
            "app.services.app_data.refresh_staged_shared_contacts", return_value=10
        ) as refresh:
            push_worker._prepare_group_for_retry(RECIPIENT, OWNER, RESOURCE)
        self.assertEqual(refresh.call_args.kwargs.get("require_complete"), True)
        self.assertEqual(self._load()["memberCount"], 10)

    def test_refresh_to_a_smaller_count_corrects_the_total(self) -> None:
        self._save(_group())
        db.write_shared_contacts(
            SHARE_ID, OWNER, "g", RESOURCE, [{"resourceName": f"people/c{i}"} for i in range(9)]
        )
        with patch("app.services.app_data.refresh_staged_shared_contacts", return_value=9):
            push_worker._prepare_group_for_retry(RECIPIENT, OWNER, RESOURCE)
        saved = self._load()
        self.assertEqual(saved["memberCount"], 9)
        self.assertFalse(push_worker._group_needs_import_job(saved, RECIPIENT))

    def test_refresh_is_not_repeated_inside_the_cooldown(self) -> None:
        self._save(_group(snapshotRefreshedAt=time.time()))
        with patch("app.services.app_data.refresh_staged_shared_contacts", return_value=10) as refresh:
            push_worker._prepare_group_for_retry(RECIPIENT, OWNER, RESOURCE)
        refresh.assert_not_called()

    def test_failed_refresh_does_not_break_the_job(self) -> None:
        self._save(_group())
        with patch(
            "app.services.app_data.refresh_staged_shared_contacts", side_effect=RuntimeError("boom")
        ):
            push_worker._prepare_group_for_retry(RECIPIENT, OWNER, RESOURCE)
        self.assertEqual(self._load()["memberCount"], 10)

    def test_short_read_never_overwrites_a_good_snapshot(self) -> None:
        from app.services import app_data

        db.write_shared_contacts(
            SHARE_ID, OWNER, "g", RESOURCE, [{"resourceName": f"people/c{i}"} for i in range(9)]
        )
        ids = [f"people/c{i}" for i in range(10)]
        with patch.object(app_data, "owner_credentials", return_value=object()), patch.object(
            app_data, "get_group_member_ids", return_value=ids
        ), patch.object(
            app_data, "get_people_batch", return_value={i: {"resourceName": i} for i in ids[:8]}
        ):
            count = app_data.refresh_staged_shared_contacts(
                OWNER, RESOURCE, SHARE_ID, require_complete=True
            )
        self.assertEqual(count, 0)
        self.assertEqual(len(db.read_shared_contacts(SHARE_ID)), 9)


class RateLimitBackoffTests(unittest.TestCase):
    class _Quota(Exception):
        def __str__(self) -> str:
            return "Quota exceeded for quota metric 'Read requests'"

    def test_retries_after_a_429_then_succeeds(self) -> None:
        calls = {"n": 0}

        def action():
            calls["n"] += 1
            if calls["n"] < 3:
                raise self._Quota()
            return "ok"

        with patch.object(rgc.time, "sleep") as sleep:
            result = rgc.read_with_rate_limit_backoff(action, deadline=time.monotonic() + 600)
        self.assertEqual(result, "ok")
        self.assertEqual(calls["n"], 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], list(rgc.RATE_LIMIT_BACKOFF_SECONDS))

    def test_gives_up_when_the_budget_would_run_out(self) -> None:
        def action():
            raise self._Quota()

        with patch.object(rgc.time, "sleep") as sleep, self.assertRaises(self._Quota):
            rgc.read_with_rate_limit_backoff(action, deadline=time.monotonic() + 1)
        sleep.assert_not_called()

    def test_other_errors_are_not_retried(self) -> None:
        calls = {"n": 0}

        def action():
            calls["n"] += 1
            raise ValueError("bad")

        with patch.object(rgc.time, "sleep"), self.assertRaises(ValueError):
            rgc.read_with_rate_limit_backoff(action, deadline=time.monotonic() + 600)
        self.assertEqual(calls["n"], 1)


if __name__ == "__main__":
    unittest.main()
