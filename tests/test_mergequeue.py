#    Copyright 2018 Argo AI, LLC.
#
#    Licensed under the Apache License, Version 2.0 (the "License");
#    you may not use this file except in compliance with the License.
#    You may obtain a copy of the License at
#
#        http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS,
#    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#    See the License for the specific language governing permissions and
#    limitations under the License.

import importlib.metadata
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from errbot.backends.base import Message
from errbot.utils import entry_point_plugins, find_roots

from mergequeue.datadog_stats import Stats as DatadogStats
from mergequeue.mergequeue import MergeQueue, MergeQueueException
from mergequeue.pr import PR, PRTransition
from mergequeue.stats import NoStats

pytest_plugins = ["errbot.backends.test"]


class FakeGHUser:
    def __init__(self, login: str = "gbinet-argo"):
        self.login = login


PENDING = "PENDING"
REQUEST_CHANGES = "REQUEST_CHANGES"
CHANGES_REQUESTED = "CHANGES_REQUESTED"
APPROVED = "APPROVED"
COMMENTED = "COMMENTED"


class FakeGHReview:
    def __init__(self, login: str = "rkeelan", state: str = APPROVED):
        self.user = FakeGHUser(login)
        self.state = state


# State
OPEN = "open"
CLOSED = "closed"

# Mergeable state
CLEAN = "clean"
BEHIND = "behind"
BLOCKED = "blocked"
UNKNOWN = "unknown"
UNSTABLE = "unstable"
DIRTY = "dirty"


class FakeGHRef:
    def __init__(self, ref: str = "develop"):
        self.ref = ref


class FakeGHPullRequest:
    def __init__(
        self,
        number: int = 12,
        user: FakeGHUser | None = None,
        state: str = OPEN,
        merged: bool = False,
        mergeable: bool = False,
        mergeable_state: str = BLOCKED,
        body: str | None = "Some stuff",
        reviews: list[FakeGHReview] | None = None,
        head: FakeGHRef | None = None,
        base: FakeGHRef | None = None,
        title: str = "New Pull Request",
    ):
        self.number = number
        self.user = user if user is not None else FakeGHUser()
        self.html_url = f"https://github.com/errbotio/err-mergequeue/pull/{number}"
        self.state = state
        self.reviews = reviews if reviews else []
        self.mergeable = mergeable
        self.mergeable_state = mergeable_state
        self.body = body
        self.head = head if head else FakeGHRef(f"feature/stuff_{number}")
        self.base = base if base else FakeGHRef()
        self.merged = merged
        self.asked_to_be_merged = False
        self.title = title
        self.edited_bases: list[str] = []
        self.edit_error = False

    def get_reviews(self):
        return self.reviews

    def merge(self, commit_title=None):
        self.asked_to_be_merged = True

    def edit(self, base=None, **kwargs):
        if self.edit_error:
            raise RuntimeError("edit failed")
        if base is not None:
            self.base = FakeGHRef(base)
            self.edited_bases.append(base)

    def add_review(self, review):
        self.reviews.append(review)

    def __hash__(self):
        return self.number

    def __eq__(self, other):
        if not isinstance(other, (PR, FakeGHPullRequest)):
            return other == self.number
        if isinstance(other, PR):
            return other.nb == self.number
        return other.number == self.number


class FakeGitRef:
    def __init__(self, ref_name: str, deleted_refs: list[str]):
        self.ref_name = ref_name
        self._deleted_refs = deleted_refs

    def delete(self):
        self._deleted_refs.append(self.ref_name)


class FakeBranch:
    def __init__(self, contexts: list[str]):
        self._contexts = contexts

    def get_required_status_checks(self):
        return SimpleNamespace(contexts=list(self._contexts))


class FakeCommit:
    def __init__(self, statuses: list[SimpleNamespace]):
        self._statuses = statuses

    def get_statuses(self):
        return list(self._statuses)


class FakeGHRepo:
    def __init__(
        self,
        injected_prs: list[FakeGHPullRequest] | None = None,
        name: str = "err-mergequeue",
        merge_result: bool = True,
        required_contexts: list[str] | None = None,
        commit_statuses: dict[str, list[SimpleNamespace]] | None = None,
    ):
        self.name = name
        self.injected_prs = list(injected_prs) if injected_prs else []
        self.merge_requests: list[tuple[str | None, str | None]] = []
        self.merge_result = merge_result
        self.deleted_refs: list[str] = []
        self.required_contexts = required_contexts or []
        self.commit_statuses = commit_statuses or {}
        self.missing_prs: set[int] = set()

    def get_pull(self, pr_nb: int):
        if pr_nb in self.missing_prs:
            raise KeyError(f"PR {pr_nb} not found")
        if pr_nb in self.injected_prs:
            return self.injected_prs[self.injected_prs.index(pr_nb)]
        return FakeGHPullRequest(number=pr_nb)

    def get_pulls(self, base=None):
        return [pr for pr in self.injected_prs if pr.base.ref == base and pr.state == OPEN and not pr.merged]

    def merge(self, base=None, head=None):
        self.merge_requests.append((base, head))
        return self.merge_result

    def get_git_ref(self, ref_name: str):
        return FakeGitRef(ref_name, self.deleted_refs)

    def get_branch(self, branch_name: str):
        return FakeBranch(self.required_contexts)

    def get_commit(self, ref: str):
        return FakeCommit(self.commit_statuses.get(ref, []))


class TestPackaging:
    def test_entry_point_registered(self):
        eps = importlib.metadata.entry_points(group="errbot.plugins")
        names = [ep.name for ep in eps]
        assert "mergequeue" in names

        ep = next(ep for ep in eps if ep.name == "mergequeue")
        plugin_cls = ep.load()
        assert plugin_cls.__name__ == "Summit"

    def test_entry_point_discovers_plug_file(self):
        paths = entry_point_plugins("errbot.plugins")
        plug_files = [Path(p) / "merge.plug" for p in paths if (Path(p) / "merge.plug").exists()]
        assert plug_files, "Expected merge.plug to be discoverable via errbot.plugins entry point"

    def test_repo_root_discovers_plug_file(self):
        repo_root = Path(__file__).resolve().parent.parent
        roots = find_roots(str(repo_root))
        expected = str(repo_root / "src" / "mergequeue")
        assert expected in roots

    def test_plugin_directory_direct_imports(self):
        plugin_dir = Path(__file__).resolve().parent.parent / "src" / "mergequeue"
        main_file = str(plugin_dir / "main.py")
        script = (
            "import sys; "
            f"sys.path.insert(0, {str(plugin_dir)!r}); "
            "import importlib.util; "
            f"spec = importlib.util.spec_from_file_location('errbot.plugins.Merge.main', {main_file!r}); "
            "mod = importlib.util.module_from_spec(spec); "
            "spec.loader.exec_module(mod); "
            "assert mod.Summit.__name__ == 'Summit'; "
            "dd = mod._load_stats_module('datadog'); "
            "assert dd.Stats.__name__ == 'Stats'"
        )
        result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=False)
        assert result.returncode == 0, result.stderr


class TestMergeQueue:
    def test_init(self):
        mq = MergeQueue(FakeGHRepo())
        assert mq.get_queue() == []
        assert mq.get_pulled_prs() == []

    def test_get_pr(self):
        repo = FakeGHRepo()
        repo.missing_prs.add(999)
        mq = MergeQueue(repo)
        pr, gh_pr = mq.get_pr(12)
        assert pr.nb == 12
        assert gh_pr.number == 12

        with pytest.raises(MergeQueueException):
            mq.get_pr(999)

    def test_ask_pr(self):
        mq = MergeQueue(FakeGHRepo())
        mq.ask_pr(13)
        assert len(mq.queue) == 1
        assert mq.queue[0].nb == 13
        with pytest.raises(MergeQueueException):
            mq.ask_pr(13)
        assert len(mq.queue) == 1

    def test_ask_pr_closed(self):
        repo = FakeGHRepo(injected_prs=[FakeGHPullRequest(14, state=CLOSED)])
        mq = MergeQueue(repo)
        with pytest.raises(MergeQueueException):
            mq.ask_pr(14)
        assert len(mq.queue) == 0

    def test_rm_pr(self):
        stats = MagicMock()
        mq = MergeQueue(FakeGHRepo(), stats=stats)
        mq.ask_pr(12)
        mq.pulled_prs.append(12)
        assert len(mq.queue) == 1

        mq.rm_pr(12)
        assert len(mq.queue) == 0
        assert mq.pulled_prs == []
        removed_event_call = stats.send_event.call_args_list[-1]
        assert removed_event_call.args[0] == "removed"
        assert isinstance(removed_event_call.args[1], PR)
        assert removed_event_call.args[1].nb == 12

        with pytest.raises(MergeQueueException):
            mq.rm_pr(14)

    def test_bless_pr(self):
        stats = MagicMock()
        mq = MergeQueue(FakeGHRepo(), stats=stats)
        mq.ask_pr(12)
        mq.bless_pr(12)
        assert mq.queue[0].blessed
        stats.send_event.assert_any_call("blessed", mq.queue[0])
        assert stats.send_metric.call_args.args[0] == "queue_time_to_bless"

        with pytest.raises(MergeQueueException):
            mq.bless_pr(13)

    def test_excommunicate_pr(self):
        mq = MergeQueue(FakeGHRepo())
        mq.ask_pr(12)
        mq.bless_pr(12)
        mq.pulled_prs.append(12)
        assert mq.queue[0].blessed
        mq.excommunicate_pr(12)
        assert not mq.queue[0].blessed
        assert 12 not in mq.pulled_prs

        with pytest.raises(MergeQueueException):
            mq.excommunicate_pr(13)

    def test_bump_pr(self):
        mq = MergeQueue(FakeGHRepo(), max_pulled_prs=2)
        mq.ask_pr(12)
        mq.ask_pr(13)
        mq.ask_pr(14)
        assert mq.queue[0].nb == 12
        with pytest.raises(MergeQueueException):
            mq.bump_pr(13)
        mq.bless_pr(12)
        mq.bless_pr(13)
        mq.bless_pr(14)
        mq.pulled_prs = [12, 14]
        mq.bump_pr(13)
        assert mq.queue[0].nb == 13
        assert mq.queue[1].nb == 12
        assert mq.pulled_prs == [13, 12]
        with pytest.raises(MergeQueueException):
            mq.bump_pr(99)

    def test_sink_pr(self):
        mq = MergeQueue(FakeGHRepo())
        mq.ask_pr(12)
        mq.ask_pr(13)
        assert mq.queue[0].nb == 12
        mq.sink_pr(12)
        assert mq.queue[0].nb == 13
        assert mq.queue[1].nb == 12

        with pytest.raises(MergeQueueException):
            mq.sink_pr(14)

    def test_check_review_counting(self):
        pr_14 = FakeGHPullRequest(14)
        repo = FakeGHRepo(injected_prs=[pr_14])
        mq = MergeQueue(repo)
        mq.ask_pr(14)
        transitions = list(mq.check())
        assert len(transitions) == 0

        pr_14.reviews.append(FakeGHReview("dugenou", APPROVED))
        transitions = list(mq.check())
        assert len(transitions) == 1
        _, [(transition, params)] = transitions[0]
        assert transition == PRTransition.GOT_POSITIVE
        assert params == 1

        pr_14.reviews.append(FakeGHReview("dugland", CHANGES_REQUESTED))
        transitions = list(mq.check())
        assert len(transitions) == 1
        _, [(transition, params)] = transitions[0]
        assert transition == PRTransition.GOT_NEGATIVE
        assert params == 1

    def test_check_merged_externally(self):
        pr_14 = FakeGHPullRequest(14)
        repo = FakeGHRepo(injected_prs=[pr_14])
        mq = MergeQueue(repo)
        mq.ask_pr(14)
        assert list(mq.check()) == []

        pr_14.merged = True
        transitions = list(mq.check())
        assert len(transitions) == 1
        _, [(transition, _)] = transitions[0]
        assert transition == PRTransition.MERGED
        assert "heads/feature/stuff_14" in repo.deleted_refs

    def test_check_merged_updates_dependent_prs(self):
        pr_parent = FakeGHPullRequest(10, head=FakeGHRef("feature/parent"), base=FakeGHRef("master"))
        pr_child = FakeGHPullRequest(11, head=FakeGHRef("feature/child"), base=FakeGHRef("feature/parent"))
        pr_child_err = FakeGHPullRequest(12, head=FakeGHRef("feature/child_err"), base=FakeGHRef("feature/parent"))
        pr_child_err.edit_error = True
        repo = FakeGHRepo(injected_prs=[pr_parent, pr_child, pr_child_err])
        mq = MergeQueue(repo)
        mq.ask_pr(10)

        transitions = list(mq.check())
        assert len(transitions) == 1
        _, trs = transitions[0]
        assert (PRTransition.NEW_CHAINED_PR, 2) in trs

        pr_parent.merged = True
        transitions = list(mq.check())
        assert len(transitions) == 1
        _, trs = transitions[0]
        assert (PRTransition.MERGED, None) in trs
        assert (PRTransition.NEW_BASE, (11, pr_child.html_url, "master")) in trs
        assert (PRTransition.NEW_BASE_ERROR, (12, pr_child_err.html_url, "master")) in trs
        assert pr_child.edited_bases == ["master"]

    def test_check_closed_releases_pulled_slot(self):
        pr_20 = FakeGHPullRequest(20)
        repo = FakeGHRepo(injected_prs=[pr_20])
        mq = MergeQueue(repo)
        mq.ask_pr(20)
        mq.pulled_prs.append(20)

        pr_20.state = CLOSED
        transitions = list(mq.check())
        assert len(transitions) == 1
        _, trs = transitions[0]
        assert trs == [(PRTransition.CLOSED, None), (PRTransition.RELEASED, None)]
        assert mq.pulled_prs == []
        assert mq.queue == []

    def test_check_merged_by_errbot(self):
        pr_14 = FakeGHPullRequest(14, reviews=[FakeGHReview("user1", APPROVED)])
        repo = FakeGHRepo(injected_prs=[pr_14])
        mq = MergeQueue(repo)
        mq.ask_pr(14)
        assert list(mq.check()) == []

        pr_14.mergeable_state = CLEAN
        pr_14.mergeable = True
        transitions = list(mq.check())
        assert len(transitions) == 1
        _, [(transition, _)] = transitions[0]
        assert transition == PRTransition.NOW_MERGEABLE

        mq.bless_pr(14)
        transitions = list(mq.check())
        assert len(transitions) == 1
        assert pr_14.asked_to_be_merged
        _, [(transition, _)] = transitions[0]
        assert transition == PRTransition.MERGING

    def test_reviews_commented_then_changes_requested(self):
        pr_1 = FakeGHPullRequest(1, reviews=[FakeGHReview("user1", APPROVED)], mergeable_state=CLEAN)
        repo = FakeGHRepo(injected_prs=[pr_1])
        mq = MergeQueue(repo, max_pulled_prs=2)

        mq.ask_pr(1)
        mq.bless_pr(1)
        assert list(mq.check()) == []

        pr_1.add_review(FakeGHReview("user1", COMMENTED))
        assert list(mq.check()) == []

        pr_1.add_review(FakeGHReview("user1", REQUEST_CHANGES))
        transitions = list(mq.check())
        assert len(transitions) == 1
        _, review_transitions = transitions[0]
        assert review_transitions[0] == (PRTransition.GOT_POSITIVE, 0)
        assert review_transitions[1] == (PRTransition.GOT_NEGATIVE, 1)

    def test_check_required_statuses_and_unstable(self):
        pr_30 = FakeGHPullRequest(
            30,
            reviews=[FakeGHReview("user1", APPROVED)],
            mergeable=True,
            mergeable_state=UNSTABLE,
        )
        repo = FakeGHRepo(
            injected_prs=[pr_30],
            required_contexts=["ci/tests", "ci/lint"],
            commit_statuses={
                "feature/stuff_30": [
                    SimpleNamespace(context="ci/tests", state="success"),
                    SimpleNamespace(context="ci/lint", state="pending"),
                ]
            },
        )
        mq = MergeQueue(repo)
        mq.ask_pr(30)
        mq.bless_pr(30)

        assert mq.get_pending_statuses(mq.queue[0]) == ["ci/lint"]
        assert mq.check_required_statuses(mq.queue[0]) is False
        assert list(mq.check()) == []
        assert not pr_30.asked_to_be_merged

        repo.commit_statuses["feature/stuff_30"][1] = SimpleNamespace(context="ci/lint", state="success")
        assert mq.get_pending_statuses(mq.queue[0]) == []
        assert mq.check_required_statuses(mq.queue[0]) is True

        transitions = list(mq.check())
        assert len(transitions) == 1
        assert pr_30.asked_to_be_merged
        _, [(transition, _)] = transitions[0]
        assert transition == PRTransition.MERGING

    def test_check_unknown_preserves_previous_state(self):
        pr_31 = FakeGHPullRequest(31, mergeable_state=CLEAN)
        repo = FakeGHRepo(injected_prs=[pr_31])
        mq = MergeQueue(repo)
        mq.ask_pr(31)

        pr_31.mergeable_state = UNKNOWN
        assert list(mq.check()) == []
        assert mq.queue[0].mergeable_state == CLEAN

    def test_check_queue_depth(self):
        pr_14 = FakeGHPullRequest(14, reviews=[FakeGHReview("user1", APPROVED)], mergeable_state=BEHIND)
        pr_15 = FakeGHPullRequest(15, reviews=[FakeGHReview("user2", APPROVED)], mergeable_state=BEHIND)
        pr_16 = FakeGHPullRequest(16, reviews=[FakeGHReview("user2", APPROVED)], mergeable_state=BEHIND)
        repo = FakeGHRepo(injected_prs=[pr_15, pr_14, pr_16])
        mq = MergeQueue(repo, max_pulled_prs=2)
        mq.ask_pr(14)
        mq.ask_pr(15)
        mq.ask_pr(16)
        assert list(mq.check()) == []

        mq.bless_pr(14)
        mq.bless_pr(15)
        mq.bless_pr(16)

        # Should pull the base branch only on 14 and 15
        transitions = list(mq.check())
        assert len(transitions) == 2
        for _, trs in transitions:
            assert trs[0][0] == PRTransition.PULLED
            assert trs[1][0] == PRTransition.PULLED_SUCCESS

        pr_14.mergeable_state = CLEAN
        pr_14.mergeable = True

        transitions = list(mq.check())
        assert len(transitions) == 2
        for pr, trs in transitions:
            if pr.nb == 14:
                assert trs[0][0] == PRTransition.NOW_MERGEABLE
                assert trs[1][0] == PRTransition.MERGING

        assert pr_14.asked_to_be_merged

        pr_14.merged = True
        pr_15.mergeable_state = BLOCKED

        transitions = list(mq.check())
        assert len(transitions) == 2
        for pr, trs in transitions:
            if pr.nb == 14:
                assert trs[0][0] == PRTransition.MERGED
            elif pr.nb == 16:
                assert trs[0][0] == PRTransition.PULLED
                assert trs[1][0] == PRTransition.PULLED_SUCCESS

        assert len(mq.pulled_prs) == 2
        pr_15.mergeable_state = DIRTY
        transitions = list(mq.check())
        assert len(transitions) == 1
        assert len(mq.pulled_prs) == 1

    def test_check_pull_failure(self):
        pr_40 = FakeGHPullRequest(40, mergeable_state=BEHIND)
        repo = FakeGHRepo(injected_prs=[pr_40], merge_result=False)
        mq = MergeQueue(repo)
        mq.ask_pr(40)
        mq.bless_pr(40)

        transitions = list(mq.check())
        assert len(transitions) == 1
        _, trs = transitions[0]
        assert trs == [(PRTransition.PULLED, None), (PRTransition.PULLED_FAILURE, None)]

    def test_default_stats_plugin(self):
        mq = MergeQueue(FakeGHRepo())
        assert isinstance(mq.stats, NoStats)

    def test_datadog_stats_bindings(self):
        pr = PR(FakeGHPullRequest(55, base=FakeGHRef("main")))
        with (
            patch("mergequeue.datadog_stats.initialize") as mock_init,
            patch("mergequeue.datadog_stats.api") as mock_api,
        ):
            stats = DatadogStats(api_key="test-dd-key")
            stats.send_event("added", pr)
            stats.send_metric("queue_time_to_merge", 42.5, pr)

        mock_init.assert_called_once_with(api_key="test-dd-key")
        mock_api.Event.create.assert_called_once()
        event_kwargs = mock_api.Event.create.call_args.kwargs
        assert event_kwargs["title"] == "PR-55 - added"
        assert "base_branch:main" in event_kwargs["tags"]
        assert "pr:55" in event_kwargs["tags"]

        mock_api.Metric.send.assert_called_once()
        metric_kwargs = mock_api.Metric.send.call_args.kwargs
        assert metric_kwargs["metric"] == "queue_time_to_merge"
        assert metric_kwargs["points"] == 42.5
        assert "metric:queue_time_to_merge" in metric_kwargs["tags"]


class TestMergeCommands:
    def _plugin_module(self, testbot):
        plugin = testbot.bot.plugin_manager.plugins["Merge"]
        return plugin, sys.modules[plugin.__class__.__module__]

    def _send_room_command(self, testbot, room, body: str, sender: str = "gbin") -> str:
        from errbot.backends.test import TestOccupant

        msg = Message(body, frm=TestOccupant(sender, room), to=room)
        testbot.bot.callback_message(msg)
        return testbot.pop_message()

    def _make_room(self, testbot, name: str = "dev-room"):
        from errbot.backends.test import TestRoom

        return TestRoom(name, bot=testbot.bot)

    def _configure_plugin(self, testbot, fake_repo: FakeGHRepo):
        _, mod = self._plugin_module(testbot)
        mock_gh = MagicMock()
        mock_gh.get_repo.return_value = fake_repo
        with patch.object(mod, "Github", return_value=mock_gh) as mock_gh_cls:
            testbot.push_message("!plugin config Merge {'github-token': 'test-token'}")
            response = testbot.pop_message()
        assert "Plugin configuration done." in response
        mock_gh_cls.assert_called_once()
        return mock_gh

    def test_plugin_loads_and_shows_in_status(self, testbot):
        testbot.push_message("!status plugins")
        assert "Merge" in testbot.pop_message()

    def test_unconfigured_commands(self, testbot):
        testbot.push_message("!merge check")
        assert "This plugin is not configured." in testbot.pop_message()

        testbot.push_message("!merge status")
        assert "This plugin is not configured." in testbot.pop_message()

        testbot.push_message("!merge config errbotio/err-mergequeue")
        assert "This plugin is not configured." in testbot.pop_message()

    def test_merge_help(self, testbot):
        testbot.push_message("!merge help")
        response = testbot.pop_message()
        assert "merge ask" in response
        assert "merge bless" in response

    def test_config_deconfig_and_saints(self, testbot):
        fake_repo = FakeGHRepo(name="err-mergequeue")
        self._configure_plugin(testbot, fake_repo)
        room = self._make_room(testbot)

        assert "Configured dev-room with this repo err-mergequeue" in self._send_room_command(
            testbot, room, "!merge config errbotio/err-mergequeue"
        )
        assert "Saint gbin" in self._send_room_command(testbot, room, "!merge saints")

        # Non-saint cannot canonize
        assert "has not achieved sainthood" in self._send_room_command(
            testbot, room, "!merge canonize @bob", sender="alice"
        )

        # Saint can canonize and defrock
        canonized = self._send_room_command(testbot, room, "!merge canonize @alice")
        assert "Saint @alice" in canonized
        defrocked = self._send_room_command(testbot, room, "!merge defrock @alice")
        assert "Saint @alice" not in defrocked

        # Deconfig
        assert "You no longer have a queue for this room dev-room" in self._send_room_command(
            testbot, room, "!merge deconfig"
        )
        assert "No queue configured" in self._send_room_command(testbot, room, "!merge deconfig")

    def test_queue_commands_and_depth(self, testbot):
        pr_12 = FakeGHPullRequest(12, title="Fix bug", body="Line 1\nLine 2")
        pr_13 = FakeGHPullRequest(13, title="Add feature", body=None)
        fake_repo = FakeGHRepo(injected_prs=[pr_12, pr_13], name="err-mergequeue")
        self._configure_plugin(testbot, fake_repo)
        room = self._make_room(testbot)

        self._send_room_command(testbot, room, "!merge config errbotio/err-mergequeue")

        # Empty queue status
        assert "No outstanding Pull Requests in the queue." in self._send_room_command(testbot, room, "!merge status")

        # Invalid PR number
        assert "Cannot convert abc to an integer" in self._send_room_command(testbot, room, "!merge ask abc")

        # Ask PRs (plain number and #number)
        assert "#12" in self._send_room_command(testbot, room, "!merge ask 12")
        ask_13 = self._send_room_command(testbot, room, "!merge ask #13")
        assert "#12" in ask_13 and "#13" in ask_13

        # List & status
        listing = self._send_room_command(testbot, room, "!merge list")
        assert "#12" in listing and "#13" in listing

        status_msg = self._send_room_command(testbot, room, "!merge status")
        assert "Fix bug" in status_msg and "Add feature" in status_msg

        # Non-saint cannot bless or change depth
        assert "has not achieved sainthood" in self._send_room_command(testbot, room, "!merge bless 13", sender="alice")
        assert "has not achieved sainthood" in self._send_room_command(testbot, room, "!merge depth 5", sender="alice")

        # Saint blesses, bumps, sinks, excommunicates, removes
        blessed = self._send_room_command(testbot, room, "!merge bless 13")
        assert ":angel:" in blessed

        bumped = self._send_room_command(testbot, room, "!merge bump 13")
        assert "#13" in bumped.splitlines()[0]

        sunk = self._send_room_command(testbot, room, "!merge sink 13")
        assert "#12" in sunk.splitlines()[0]

        assert "Blessed PRs pull base count set to 5" in self._send_room_command(testbot, room, "!merge depth 5")

        # Verbose status yields two messages (PR list + depth status)
        from errbot.backends.test import TestOccupant

        msg = Message("!merge status -v", frm=TestOccupant("gbin", room), to=room)
        testbot.bot.callback_message(msg)
        verbose_list = testbot.pop_message()
        depth_info = testbot.pop_message()
        assert "Line 1" in verbose_list
        assert "Blessed PRs depth set to 5." in depth_info

        excomm = self._send_room_command(testbot, room, "!merge excommunicate 13")
        assert ":angel:" not in excomm

        after_rm = self._send_room_command(testbot, room, "!merge rm 12")
        assert "#12" not in after_rm and "#13" in after_rm

    def test_merge_check_notifications_and_chained_base_update(self, testbot):
        pr_parent = FakeGHPullRequest(
            10,
            user=FakeGHUser("octocat"),
            head=FakeGHRef("feature/parent"),
            base=FakeGHRef("master"),
        )
        pr_child = FakeGHPullRequest(
            11,
            head=FakeGHRef("feature/child"),
            base=FakeGHRef("feature/parent"),
        )
        fake_repo = FakeGHRepo(injected_prs=[pr_parent, pr_child], name="err-mergequeue")
        self._configure_plugin(testbot, fake_repo)
        plugin, _ = self._plugin_module(testbot)
        room = self._make_room(testbot)

        # Simulate optional GHStatus mapping
        fake_gh_status = MagicMock()
        fake_gh_status.USERS = "users"
        fake_gh_status.__contains__.side_effect = lambda k: k == "users"
        fake_gh_status.__getitem__.side_effect = lambda k: {"@octo": "octocat"}
        plugin.gh_status = fake_gh_status

        self._send_room_command(testbot, room, "!merge config errbotio/err-mergequeue")
        self._send_room_command(testbot, room, "!merge ask 10")

        from errbot.backends.test import TestOccupant

        pr_parent.merged = True
        msg = Message("!merge check", frm=TestOccupant("gbin", room), to=room)
        testbot.bot.callback_message(msg)

        messages = [testbot.pop_message() for _ in range(3)]
        combined = "\n".join(messages)
        assert "merged" in combined
        assert f"Updated base of 11 ({pr_child.html_url}) to master" in combined
        assert "Check done." in combined

    def test_merge_statsplugin(self, testbot):
        fake_repo = FakeGHRepo(name="err-mergequeue")
        self._configure_plugin(testbot, fake_repo)
        room = self._make_room(testbot)

        self._send_room_command(testbot, room, "!merge config errbotio/err-mergequeue")

        with patch("mergequeue.datadog_stats.initialize") as mock_init:
            resp = self._send_room_command(testbot, room, "!merge statsplugin datadog my-api-key")
        assert resp == "datadog plugin configured!"
        mock_init.assert_called_once_with(api_key="my-api-key")

        missing = self._send_room_command(testbot, room, "!merge statsplugin nonexistent my-api-key")
        assert missing == "The nonexistent plugin does not exist"
