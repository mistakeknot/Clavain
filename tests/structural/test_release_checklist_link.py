"""The release checklist's steps for the skills link: swap in one step, or stop and change nothing."""

import os
from pathlib import Path
import re
import subprocess
import sys
import textwrap

import pytest


@pytest.fixture
def swap(project_root: Path, tmp_path: Path):
    text = (project_root / "docs/release-checklist.md").read_text(encoding="utf-8")
    block = re.search(r"^   python3 - .*?<<'PY'\n(.*?)^   PY$", text, re.S | re.M)
    assert block, "the skills-link steps are missing"
    code = textwrap.dedent(block[1])

    def run(link: Path, new: str) -> int:
        done = subprocess.run([sys.executable, "-", str(link), new], input=code, text=True, cwd=tmp_path, capture_output=True)
        run.printed = done.stdout
        return done.returncode

    return run


@pytest.fixture
def versions(tmp_path: Path) -> list[str]:
    paths = []
    for version in ("1", "2", "3"):
        page = tmp_path / version / "skills" / "using-clavain" / "SKILL.md"
        page.parent.mkdir(parents=True)
        page.write_text(version)
        paths.append(str(tmp_path / version / "skills"))
    return paths


def test_swap_and_undo(swap, versions, tmp_path: Path) -> None:
    link = tmp_path / "clavain"
    link.symlink_to(versions[0])
    for target in (versions[1], versions[0]):
        assert swap(link, target) == 0
        assert os.readlink(link) == target
        assert not os.path.lexists(f"{link}.new")


def test_a_relative_old_target_is_printed_as_a_full_path_that_undoes_the_swap(swap, versions, tmp_path: Path) -> None:
    link = tmp_path / "links" / "clavain"
    link.parent.mkdir()
    link.symlink_to(os.path.relpath(versions[0], link.parent))
    assert swap(link, versions[1]) == 0
    first = swap.printed.splitlines()[0]
    assert first == f"was {versions[0]}"
    assert swap(link, first.removeprefix("was ")) == 0
    assert os.path.samefile(link, versions[0])


def test_undo_finds_the_real_old_folder_when_a_parent_is_itself_a_link(swap, versions, tmp_path: Path) -> None:
    real, seen = tmp_path / "real" / "links", tmp_path / "seen" / "links"
    real.mkdir(parents=True)
    seen.parent.mkdir()
    seen.symlink_to(real)
    for home in (real.parent, seen.parent):  # the second is where "../old" would point if taken literally
        page = home / "old" / "using-clavain" / "SKILL.md"
        page.parent.mkdir(parents=True)
        page.write_text(home.name)
    link = seen / "clavain"
    link.symlink_to("../old")
    assert swap(link, versions[1]) == 0
    assert swap(link, swap.printed.splitlines()[0].removeprefix("was ")) == 0
    assert os.path.samefile(link, real.parent / "old")


def test_a_link_whose_old_folder_is_gone_can_still_be_moved(swap, versions, tmp_path: Path) -> None:
    link = tmp_path / "clavain"
    link.symlink_to(tmp_path / "gone")
    assert swap(link, versions[1]) == 0
    assert swap.printed.splitlines()[0] == f"was {tmp_path / 'gone'}"
    assert os.readlink(link) == versions[1]


@pytest.mark.parametrize("leftover", ["the new version", "an older version", "nothing"])
def test_a_leftover_from_an_earlier_try_stops_the_swap(swap, versions, tmp_path: Path, leftover: str) -> None:
    link = tmp_path / "clavain"
    link.symlink_to(versions[1])
    staged = {"the new version": versions[2], "an older version": versions[0], "nothing": str(tmp_path / "gone")}[leftover]
    os.symlink(staged, f"{link}.new")
    assert swap(link, versions[2]) != 0
    assert os.readlink(link) == versions[1]
    assert os.readlink(f"{link}.new") == staged
    assert sorted(os.listdir(versions[2])) == ["using-clavain"]


def test_wrong_targets_and_ordinary_folders_are_left_alone(swap, versions, tmp_path: Path) -> None:
    link = tmp_path / "clavain"
    link.symlink_to(versions[0])
    for target in (str(tmp_path / "gone"), str(tmp_path), os.path.relpath(versions[1], tmp_path)):
        assert swap(link, target) != 0
        assert os.readlink(link) == versions[0]
        assert not os.path.lexists(f"{link}.new")
    folder = tmp_path / "folder"
    folder.mkdir()
    assert swap(folder, versions[1]) != 0
    assert folder.is_dir() and not folder.is_symlink()
    assert not os.path.lexists(f"{folder}.new")
