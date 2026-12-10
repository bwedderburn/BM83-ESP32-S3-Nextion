"""Verify Dependabot provenance updates without changing GitHub state."""

import base64
from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path
from unittest.mock import Mock, call

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/refresh_native_dependency_hashes.py"
SPEC = importlib.util.spec_from_file_location("refresh_native_dependency_hashes", SCRIPT)
REFRESH = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(REFRESH)

REPO_NAME = "owner/native-recipe"
REPO = f"repos/{REPO_NAME}"
REPO_ID = 1234
HEAD = "a" * 40
BASE = "b" * 40
MERGE_BASE = "d" * 40
BRANCH = "dependabot/pip/tools/circuitpython-runtime/native-build-recipe-abc"
AUTHOR = {"id": 49699333, "login": "dependabot[bot]"}
COMMITTER = {"id": 19864447, "login": "web-flow"}
MAIN_ENDPOINT = f"{REPO}/git/ref/heads/main"
COMPARE_ENDPOINT = f"{REPO}/compare/{BASE}...{HEAD}"
PULL_ENDPOINT = f"{REPO}/pulls/217"


@pytest.fixture
def recipe():
    pins = {
        "sources": {"esp_idf": {"commit": "unchanged"}},
        "reference_tools": {"constraints_sha256": "1" * 64},
        "security_build": {
            "cryptography": "50.0.2",
            "constraints_sha256": "2" * 64,
            "requirements_sha256": "3" * 64,
        },
        "runtime_patches": {"test": {"sha256": "4" * 64}},
    }
    return {
        REFRESH.PINS: (json.dumps(pins, indent=2) + "\n").encode("utf-8"),
        REFRESH.REQUIREMENTS: b"# Preserve whitespace\ncryptography==50.0.2\nidna==3.21  \n",
        REFRESH.CONSTRAINTS: b"# No final newline\nidna>=3.20",
    }


@pytest.fixture
def pull():
    return {
        "number": 217,
        "state": "open",
        "user": AUTHOR.copy(),
        "head": {"repo": {"id": REPO_ID}, "ref": BRANCH, "sha": HEAD},
        "base": {"repo": {"id": REPO_ID}, "ref": "main", "sha": BASE},
    }


@pytest.fixture
def comparison():
    return {
        "merge_base_commit": {"sha": BASE},
        "total_commits": 1,
        "commits": [{"author": AUTHOR.copy(), "committer": COMMITTER.copy(),
                     "commit": {"verification": {"verified": True}}}],
        "files": [{"filename": REFRESH.REQUIREMENTS, "status": "modified"},
                  {"filename": REFRESH.CONSTRAINTS, "status": "modified"}],
    }


@pytest.fixture
def github(monkeypatch, recipe, pull, comparison):
    responses = {
        COMPARE_ENDPOINT: comparison,
        PULL_ENDPOINT: deepcopy(pull),
        MAIN_ENDPOINT: {"object": {"sha": BASE}},
        "graphql": {"data": {"createCommitOnBranch": {"commit": {"oid": "c" * 40}}}},
    }
    tree = []
    for index, (path, content) in enumerate(recipe.items(), start=1):
        sha = str(index) * 40
        tree.append({"path": path, "sha": sha, "mode": "100644", "type": "blob"})
        responses[f"{REPO}/git/blobs/{sha}"] = {
            "encoding": "base64",
            "content": base64.encodebytes(content).decode("ascii"),
        }
    responses[f"{REPO}/git/trees/{HEAD}?recursive=1"] = {"truncated": False, "tree": tree}
    mock_api = Mock(side_effect=lambda endpoint, *args, **kwargs: responses[endpoint])
    monkeypatch.setattr(REFRESH, "api", mock_api)
    return mock_api, responses


@pytest.fixture
def behind(github, comparison, pull):
    mock_api, responses = github
    stale_reported_base = "f" * 40
    pull["base"]["sha"] = stale_reported_base
    responses[PULL_ENDPOINT]["base"]["sha"] = stale_reported_base
    comparison["merge_base_commit"]["sha"] = MERGE_BASE
    tree = deepcopy(responses[f"{REPO}/git/trees/{HEAD}?recursive=1"])
    # The bot changed dependency bytes; the old and current main states agree.
    for entry in tree["tree"]:
        if entry["path"] == REFRESH.REQUIREMENTS:
            entry["sha"] = "4" * 40
        elif entry["path"] == REFRESH.CONSTRAINTS:
            entry["sha"] = "5" * 40
    responses[f"{REPO}/git/trees/{MERGE_BASE}?recursive=1"] = tree
    current_tree = deepcopy(tree)
    current_tree["tree"].append({"path": "docs/history.md", "type": "blob", "mode": "100644", "sha": "6" * 40})
    responses[f"{REPO}/git/trees/{BASE}?recursive=1"] = current_tree
    return mock_api, responses


def test_update_hashes_exact_input_bytes_and_changes_only_active_hashes(recipe):
    expected = json.loads(recipe[REFRESH.PINS])
    requirements_sha = hashlib.sha256(recipe[REFRESH.REQUIREMENTS]).hexdigest()
    constraints_sha = hashlib.sha256(recipe[REFRESH.CONSTRAINTS]).hexdigest()
    expected["security_build"]["requirements_sha256"] = requirements_sha
    expected["security_build"]["constraints_sha256"] = constraints_sha

    updated = REFRESH.updated_pins(recipe)
    assert json.loads(updated) == expected
    expected_bytes = recipe[REFRESH.PINS].replace(b"2" * 64, constraints_sha.encode("ascii"))
    assert updated == expected_bytes.replace(b"3" * 64, requirements_sha.encode("ascii"))
    assert updated.endswith(b"\n")
    assert REFRESH.updated_pins({**recipe, REFRESH.PINS: updated}) is None


def test_noncanonical_pin_format_requires_manual_review(recipe):
    recipe[REFRESH.PINS] += b"\n"

    with pytest.raises(ValueError, match="canonical formatting"):
        REFRESH.updated_pins(recipe)


@pytest.mark.parametrize("requirements", [
    b"cryptography==50.0.3\n",
    b"cryptography>=50.0.2\n",
    b"cryptography==50.0.2\ncryptography==50.0.2\n",
])
def test_changed_or_ambiguous_crypto_requires_manual_review(recipe, requirements):
    recipe[REFRESH.REQUIREMENTS] = requirements

    with pytest.raises(ValueError, match="reviewed builder version"):
        REFRESH.updated_pins(recipe)


@pytest.mark.parametrize("filename", [REFRESH.REQUIREMENTS, REFRESH.CONSTRAINTS])
def test_crlf_inputs_cannot_be_hashed_for_reviewed_recipe(recipe, filename):
    recipe[filename] += b"\r\n"

    with pytest.raises(ValueError, match="must use LF"):
        REFRESH.updated_pins(recipe)


@pytest.mark.parametrize("alterations", [
    {"head": {"repo": {"id": 4321}, "ref": BRANCH}},
    {"user": {"id": 4321, "login": "dependabot[bot]"}},
    {"user": {"id": 4321, "login": "reviewer"}},
    {"head": {"repo": {"id": REPO_ID}, "ref": "dependabot/pip/project-idna-3.21"}},
    {"state": "closed"},
])
def test_main_ignores_ineligible_pull_requests(monkeypatch, pull, alterations):
    pull.update(alterations)
    mock_api = Mock(return_value=[[pull]])
    monkeypatch.setattr(REFRESH, "api", mock_api)
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO_NAME)
    monkeypatch.setenv("GITHUB_REPOSITORY_ID", str(REPO_ID))

    REFRESH.main()

    mock_api.assert_called_once_with(f"{REPO}/pulls?state=open&base=main", "--paginate", "--slurp")


@pytest.mark.parametrize("extra_file", [
    {"filename": REFRESH.PINS, "status": "modified"},
    {"filename": ".github/workflows/python-package.yml", "status": "modified"},
    {"filename": REFRESH.REQUIREMENTS, "status": "renamed"},
])
def test_unapproved_diff_cannot_mutate_branch(github, pull, comparison, extra_file):
    mock_api, _ = github
    comparison["files"].append(extra_file)

    REFRESH.refresh(REPO_NAME, REPO_ID, pull)

    assert mock_api.call_args_list == [call(MAIN_ENDPOINT), call(COMPARE_ENDPOINT)]


@pytest.mark.parametrize("author, verified", [({"id": 4321, "login": "reviewer"}, True), (AUTHOR, False)])
def test_human_or_unverified_commit_cannot_mutate_branch(github, pull, comparison, author, verified):
    mock_api, _ = github
    comparison["commits"][0]["author"] = author
    comparison["commits"][0]["commit"]["verification"]["verified"] = verified

    REFRESH.refresh(REPO_NAME, REPO_ID, pull)

    assert mock_api.call_args_list == [call(MAIN_ENDPOINT), call(COMPARE_ENDPOINT)]


def test_spoofed_bot_author_cannot_mutate_branch(github, pull, comparison):
    mock_api, _ = github
    comparison["commits"][0]["committer"] = {"id": 4321, "login": "reviewer"}

    REFRESH.refresh(REPO_NAME, REPO_ID, pull)

    assert mock_api.call_args_list == [call(MAIN_ENDPOINT), call(COMPARE_ENDPOINT)]


def test_behind_branch_with_same_recipe_uses_live_main_and_hashes_head(behind, pull, recipe):
    mock_api, _ = behind

    REFRESH.refresh(REPO_NAME, REPO_ID, pull)

    assert mock_api.call_args_list[:2] == [call(MAIN_ENDPOINT), call(COMPARE_ENDPOINT)]
    for revision in (MERGE_BASE, BASE, HEAD):
        mock_api.assert_any_call(f"{REPO}/git/trees/{revision}?recursive=1")
    assert mock_api.call_args_list[-3:-1] == [call(PULL_ENDPOINT), call(MAIN_ENDPOINT)]
    assert mock_api.call_args.args == ("graphql", "--input", "-")
    transaction = mock_api.call_args.kwargs["data"]["variables"]["input"]
    assert transaction["expectedHeadOid"] == HEAD
    additions = transaction["fileChanges"]["additions"]
    assert additions == [{"path": REFRESH.PINS,
                          "contents": base64.b64encode(REFRESH.updated_pins(recipe)).decode("ascii")}]


@pytest.mark.parametrize("path", [REFRESH.REQUIREMENTS, REFRESH.CONSTRAINTS, REFRESH.PINS])
def test_behind_branch_with_changed_recipe_cannot_mutate_branch(behind, pull, path, capsys):
    mock_api, responses = behind
    tree = responses[f"{REPO}/git/trees/{BASE}?recursive=1"]["tree"]
    next(entry for entry in tree if entry["path"] == path)["sha"] = "9" * 40

    REFRESH.refresh(REPO_NAME, REPO_ID, pull)

    assert "native recipe on main changed" in capsys.readouterr().out
    assert all(request.args[0] != "graphql" for request in mock_api.call_args_list)
    assert call(f"{REPO}/git/trees/{HEAD}?recursive=1") not in mock_api.call_args_list


@pytest.mark.parametrize("revision", [MERGE_BASE, BASE])
def test_executable_recipe_input_on_either_base_cannot_mutate_branch(behind, pull, revision, capsys):
    mock_api, responses = behind
    tree = responses[f"{REPO}/git/trees/{revision}?recursive=1"]["tree"]
    next(entry for entry in tree if entry["path"] == REFRESH.REQUIREMENTS)["mode"] = "100755"

    REFRESH.refresh(REPO_NAME, REPO_ID, pull)

    assert "must be a regular Git file" in capsys.readouterr().out
    assert all(request.args[0] != "graphql" for request in mock_api.call_args_list)


def test_malformed_head_cannot_compare_or_mutate_branch(github, pull):
    mock_api, _ = github
    pull["head"]["sha"] = "shortref"

    with pytest.raises(ValueError, match="full commit IDs"):
        REFRESH.refresh(REPO_NAME, REPO_ID, pull)

    mock_api.assert_not_called()


def test_symlink_recipe_input_cannot_mutate_branch(github, pull, capsys):
    mock_api, responses = github
    tree = responses[f"{REPO}/git/trees/{HEAD}?recursive=1"]["tree"]
    requirements = next(entry for entry in tree if entry["path"] == REFRESH.REQUIREMENTS)
    requirements["mode"] = "120000"

    REFRESH.refresh(REPO_NAME, REPO_ID, pull)

    assert "must be a regular Git file" in capsys.readouterr().out
    assert mock_api.call_args_list == [
        call(MAIN_ENDPOINT),
        call(COMPARE_ENDPOINT),
        call(f"{REPO}/git/trees/{HEAD}?recursive=1"),
    ]


def test_commit_updates_only_pins_and_compares_exact_head(github, recipe, pull):
    mock_api, _ = github

    REFRESH.refresh(REPO_NAME, REPO_ID, pull)

    assert mock_api.call_args_list[:2] == [call(MAIN_ENDPOINT), call(COMPARE_ENDPOINT)]
    assert mock_api.call_args_list[-3:-1] == [call(PULL_ENDPOINT), call(MAIN_ENDPOINT)]
    commit = mock_api.call_args
    assert commit.args == ("graphql", "--input", "-")
    data = commit.kwargs["data"]
    assert "createCommitOnBranch" in data["query"]
    assert data["variables"]["input"] == {
        "branch": {"repositoryNameWithOwner": REPO_NAME, "branchName": BRANCH},
        "expectedHeadOid": HEAD,
        "message": {"headline": REFRESH.HEADLINE},
        "fileChanges": {"additions": [{
            "path": REFRESH.PINS,
            "contents": base64.b64encode(REFRESH.updated_pins(recipe)).decode("ascii"),
        }]},
    }


def test_matching_hashes_do_not_submit_commit(github, recipe, pull, capsys):
    mock_api, responses = github
    tree = responses[f"{REPO}/git/trees/{HEAD}?recursive=1"]["tree"]
    pin_sha = next(entry["sha"] for entry in tree if entry["path"] == REFRESH.PINS)
    responses[f"{REPO}/git/blobs/{pin_sha}"]["content"] = base64.b64encode(
        REFRESH.updated_pins(recipe)).decode("ascii")

    REFRESH.refresh(REPO_NAME, REPO_ID, pull)

    assert "hashes already match" in capsys.readouterr().out
    assert all(request.args[0] != "graphql" for request in mock_api.call_args_list)


def test_moved_main_tip_cannot_mutate_branch(github, pull, capsys):
    mock_api, responses = github
    main_tips = iter(({"object": {"sha": BASE}}, {"object": {"sha": "e" * 40}}))

    def moving_main(endpoint, *args, **kwargs):
        return next(main_tips) if endpoint == MAIN_ENDPOINT else responses[endpoint]

    mock_api.side_effect = moving_main

    REFRESH.refresh(REPO_NAME, REPO_ID, pull)

    assert "branch changed" in capsys.readouterr().out
    assert mock_api.call_args_list[:2] == [call(MAIN_ENDPOINT), call(COMPARE_ENDPOINT)]
    assert mock_api.call_args_list[-2:] == [call(PULL_ENDPOINT), call(MAIN_ENDPOINT)]
    assert all(request.args[0] != "graphql" for request in mock_api.call_args_list)


@pytest.mark.parametrize("side, changes", [
    ("head", {"sha": "e" * 40}),
    ("base", {"ref": "release"}),
    ("base", {"repo": {"id": 4321}}),
])
def test_moved_head_or_retargeted_pr_cannot_mutate_branch(github, pull, capsys, side, changes):
    mock_api, responses = github
    responses[PULL_ENDPOINT][side].update(changes)

    REFRESH.refresh(REPO_NAME, REPO_ID, pull)

    assert "branch changed" in capsys.readouterr().out
    assert mock_api.call_args == call(PULL_ENDPOINT)
    assert all(request.args[0] != "graphql" for request in mock_api.call_args_list)
