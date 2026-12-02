#!/usr/bin/env python3
"""Resolve reporting identifiers without returning transport URLs."""

from functools import partial
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from time import monotonic
from urllib.parse import urlsplit


REPOSITORY = r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+"
PROJECT = r"[\w][\w .()'&+-]{0,127}"


def command(args, *, deadline, env=None):
    remaining = deadline - monotonic()
    if remaining <= 0:
        return ""
    try:
        return subprocess.run(
            args, check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, timeout=remaining, env=env,
        ).stdout
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return ""


def repo_slug(value):
    if re.fullmatch(REPOSITORY, value) and not {".", ".."}.intersection(value.split("/")):
        return value
    return None


def github_path(value, schemes):
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 for c in value):
        return ""
    try:
        url = urlsplit(value)
        if url.scheme in schemes and url.hostname == "github.com" and url.port is None:
            return url.path.removeprefix("/")
    except ValueError:
        pass
    return ""


def origin_repository(git):
    urls = git("config", "--local", "--null", "--get-all", "remote.origin.url").split("\0")
    if len(urls) != 2 or urls[1] != "":
        return None
    remote = urls[0]
    scp = re.fullmatch(r"(?:[A-Za-z0-9._-]+@)?github\.com:(.+)", remote, re.IGNORECASE)
    path = scp[1] if scp else github_path(remote, {"https", "http", "ssh", "git"})
    return repo_slug(path.removesuffix("/").removesuffix(".git"))


def bb_json(run, *args):
    if not re.fullmatch(r"(?:env|proj)_[A-Za-z0-9_-]+", args[-1]):
        return {}
    raw = run([os.environ.get("BB_CLI") or "bb", *args, "--json"])
    try:
        result = json.loads(raw)
        return result if isinstance(result, dict) else {}
    except ValueError:
        return {}


def bb_pr_number(run, environment, branch, repository):
    if (not repository or not branch or branch != environment.get("branchName")
            or not environment.get("defaultBranch") or branch == environment["defaultBranch"]):
        return None
    result = bb_json(run, "pull-request", "show", environment["id"])
    pull = result.get("pullRequest")
    if result.get("outcome") != "available" or not isinstance(pull, dict):
        return None
    number = pull.get("number")
    if (type(number) is not int or not 0 < number <= 2**53 - 1
            or pull.get("headRefName") != branch or pull.get("state") not in ("open", "draft")):
        return None
    path = github_path(pull.get("url"), {"https"})
    if path.lower() == f"{repository}/pull/{number}".lower():
        return number
    return None


def attribution(workdir, review_repo, review_pr):
    # One time budget for all best-effort lookups on the launch path.
    run = partial(command, deadline=monotonic() + 3)
    # Ambient Git directory overrides may refer to the caller, not dispatch -C.
    git_env = dict(os.environ)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"):
        git_env.pop(key, None)

    def git(*args):
        return run(["git", "-C", workdir, *args], env=git_env)

    origin = origin_repository(git)
    target = repo_slug(review_repo)
    repository = target or origin
    pr_number = int(review_pr) if target and re.fullmatch(r"[1-9][0-9]{0,8}", review_pr) else None
    result = {"project": None, "repository": repository, "pr_number": pr_number}

    environment_id = os.environ.get("BB_ENVIRONMENT_ID", "")
    project_id = os.environ.get("BB_PROJECT_ID", "")
    if not environment_id or not project_id:
        return result
    environment = bb_json(run, "environment", "show", environment_id)
    path = environment.get("path")
    if (environment.get("id") != environment_id or environment.get("projectId") != project_id
            or not isinstance(path, str) or not Path(path).is_absolute()):
        return result
    workspace = Path(os.path.realpath(path))
    checkout = Path(os.path.realpath(workdir))
    if workspace != checkout:
        git_root = git("rev-parse", "--show-toplevel").rstrip("\n")
        if not git_root or workspace != Path(os.path.realpath(git_root)):
            return result

    if target and origin and target.casefold() != origin.casefold():
        return result
    project = bb_json(run, "project", "show", project_id)
    name = project.get("name")
    if (project.get("id") == project_id and project.get("kind") == "standard"
            and isinstance(name, str) and name == name.strip()
            and name.casefold() != "personal" and re.fullmatch(PROJECT, name)):
        result["project"] = name
    if not review_repo:
        branch = git("symbolic-ref", "--quiet", "--short", "HEAD").rstrip("\n")
        result["pr_number"] = bb_pr_number(run, environment, branch, repository)
    return result


if __name__ == "__main__":
    print(json.dumps(attribution(*sys.argv[1:])))
