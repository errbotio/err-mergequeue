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

import time
from enum import Enum, auto
from typing import Any

from github.PullRequest import PullRequest


class PR:
    """
    This is our internal representation of a PR.
    """

    def __init__(self, gh_pr: PullRequest, dependents: list["PR"] | None = None):
        self.nb = gh_pr.number
        self.blessed = False
        self.url = gh_pr.html_url
        self.user = gh_pr.user.login
        self.state = gh_pr.state
        self.positive = 0
        self.negative = 0
        self.pending = 0
        reviews = gh_pr.get_reviews()
        reviewers = []
        for review in reversed(list(reviews)):
            if review.user is not None and review.user.login not in reviewers:
                if review.state != "COMMENTED":
                    reviewers.append(review.user.login)
                    if review.state == "APPROVED":
                        self.positive += 1
                    elif review.state in ("REQUEST_CHANGES", "CHANGES_REQUESTED"):
                        self.negative += 1
                    elif review.state in ("PENDING", ""):
                        self.pending += 1

        self.mergeable = gh_pr.mergeable
        self.mergeable_state = gh_pr.mergeable_state
        self.title = gh_pr.title
        self.description = gh_pr.body or ""

        self.head = gh_pr.head.ref
        self.base = gh_pr.base.ref
        self._dependents = dependents if dependents else []
        self.start_time = self.generate_start_time()

    @staticmethod
    def generate_start_time() -> float:
        return time.time()

    @property
    def dependents(self) -> list["PR"]:
        return self._dependents

    @dependents.setter
    def dependents(self, value: list["PR"]):
        self._dependents = value

    def is_ready_to_merge(self) -> bool:
        """
        Determine if this PR has met the requirements to be merged.
        """
        return bool(
            self.positive > 0
            and self.negative < 1
            and self.pending < 1
            and self.mergeable
            and self.blessed
            and self.mergeable_state in ("clean", "behind")
        )

    def __hash__(self):
        return self.nb

    def __eq__(self, other):
        if not isinstance(other, PR):
            return other == self.nb  # so you can find them by number
        return other.nb == self.nb

    def __str__(self):
        blessed = ":angel:" if self.blessed else ""
        return f"[#{self.nb}]({self.url}) {blessed} ({self.user})"

    def get_queue_time(self) -> float:
        """Return how long a PR has been in the queue."""
        return time.time() - self.start_time


class PRTransition(Enum):
    """
    Various transitions of states for a PR.
    """

    NEW_BASE = auto()
    NEW_BASE_ERROR = auto()
    GOT_POSITIVE = auto()
    GOT_NEGATIVE = auto()
    NO_LONGER_MERGEABLE = auto()
    NOW_MERGEABLE = auto()
    NEW_CHAINED_PR = auto()
    MERGING = auto()
    MERGED = auto()
    PULLED = auto()
    PULLED_SUCCESS = auto()
    PULLED_FAILURE = auto()
    RELEASED = auto()
    CLOSED = auto()


# This defines the feedback for a PR and the various states it went through.
PRTransitionParams = tuple[PRTransition, Any]
