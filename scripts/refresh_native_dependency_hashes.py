#!/usr/bin/env python3
"""Refresh only the active native-build dependency digests on Dependabot PRs."""

import base64
import hashlib
import json
import os
import re
import subprocess  # nosec B404


RECIPE = "tools/circuitpython-runtime/"
REQUIREMENTS = RECIPE + "requirements-build.txt"
CONSTRAINTS = RECIPE + "espidf.constraints.v6.0.txt"
PINS = RECIPE + "source-pins.json"
BRANCH_PREFIX = "dependabot/pip/" + RECIPE
DEPENDABOT_ID = 49699333
HEADLINE = "ci: refresh native build dependency hashes [skip dependabot]"
CREATE_COMMIT = """
mutation($input: CreateCommitOnBranchInput!) {
  createCommitOnBranch(input: $input) { commit { oid } }
}
"""


def api(endpoint, *options, data=None):
    # Invoke the runner's GitHub CLI with fixed argv and without a shell.
    result = subprocess.run(  # nosec B603 B607
        ["gh", "api", endpoint, *options],
        input=json.dumps(data) if data is not None else None,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(result.stdout)


def is_dependabot(user):
    return bool(user and user["id"] == DEPENDABOT_ID and user["login"] == "dependabot[bot]")


def native_pull(pull, repo_id):
    head, base = pull["head"], pull["base"]
    return (pull["state"] == "open" and is_dependabot(pull["user"])
            and base["ref"] == "main" and base["repo"]["id"] == repo_id
            and (head["repo"] or {}).get("id") == repo_id
            and head["ref"].startswith(BRANCH_PREFIX))


def dependency_only(comparison):
    files = comparison["files"]
    commits = comparison["commits"]
    # Only attach the rebase marker to a branch with no human commits in its diff.
    return (bool(files) and all(
        file["status"] == "modified" and file["filename"] in (REQUIREMENTS, CONSTRAINTS)
        for file in files
    ) and comparison["total_commits"] == len(commits) and bool(commits) and all(
        is_dependabot(commit["author"])
        and (commit["committer"] or {}).get("id") == 19864447  # GitHub web-flow signer
        and commit["commit"]["verification"]["verified"]
        for commit in commits
    ))


def recipe_blobs(repo, revision):
    tree = api(f"{repo}/git/trees/{revision}?recursive=1")
    if tree["truncated"]:
        raise ValueError("GitHub returned an incomplete recipe tree")
    entries = {entry["path"]: entry for entry in tree["tree"]}
    objects = {}
    for path in (REQUIREMENTS, CONSTRAINTS, PINS):
        entry = entries.get(path, {})
        if entry.get("type") != "blob" or entry.get("mode") != "100644":
            raise ValueError(f"{path} must be a regular Git file")
        objects[path] = entry["sha"]
    return objects


def read_recipe(repo, head):
    result = {}
    for path, oid in recipe_blobs(repo, head).items():
        blob = api(f"{repo}/git/blobs/{oid}")
        if blob["encoding"] != "base64":
            raise ValueError(f"{path} blob was not returned as base64")
        result[path] = base64.b64decode(blob["content"])
    return result


def encode_pins(pins):
    return (json.dumps(pins, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def updated_pins(recipe):
    pins = json.loads(recipe[PINS])
    if encode_pins(pins) != recipe[PINS]:
        raise ValueError("source-pins.json requires its existing canonical formatting")
    active = pins["security_build"]
    requirements = recipe[REQUIREMENTS]
    if b"\r" in requirements or b"\r" in recipe[CONSTRAINTS]:
        raise ValueError("native build inputs must use LF")
    crypto = re.findall(rb"^cryptography==([^\s#]+)[ \t]*$", requirements, re.MULTILINE)
    if crypto != [active["cryptography"].encode("ascii")]:
        raise ValueError("cryptography also requires updating the reviewed builder version")
    hashes = {
        "requirements_sha256": hashlib.sha256(requirements).hexdigest(),
        "constraints_sha256": hashlib.sha256(recipe[CONSTRAINTS]).hexdigest(),
    }
    if all(active[key] == digest for key, digest in hashes.items()):
        return None
    active.update(hashes)
    return encode_pins(pins)


def refresh(repo_name, repo_id, pull):
    repo = f"repos/{repo_name}"
    number = int(pull["number"])
    head = pull["head"]["sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ValueError("GitHub did not return full commit IDs")
    base = api(f"{repo}/git/ref/heads/main")["object"]["sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", base):
        raise ValueError("GitHub did not return full commit IDs")
    comparison = api(f"{repo}/compare/{base}...{head}")
    if not dependency_only(comparison):
        print(f"PR #{number}: skipped because the diff is outside the signed Dependabot dependency scope.")
        return

    ancestor = comparison["merge_base_commit"]["sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", ancestor):
        raise ValueError("GitHub did not return a full merge-base commit ID")
    try:
        # Main can move independently of the recipe this PR will merge.
        if ancestor != base and recipe_blobs(repo, ancestor) != recipe_blobs(repo, base):
            print(f"PR #{number}: skipped because the native recipe on main changed since the branch point.")
            return
        new_pins = updated_pins(read_recipe(repo, head))
    except ValueError as exc:
        print(f"PR #{number}: manual review required ({exc}).")
        return
    if new_pins is None:
        print(f"PR #{number}: hashes already match.")
        return

    live = api(f"{repo}/pulls/{number}")
    if (not native_pull(live, repo_id)
            or live["head"]["ref"] != pull["head"]["ref"]
            or live["head"]["sha"] != head
            or api(f"{repo}/git/ref/heads/main")["object"]["sha"] != base):
        print(f"PR #{number}: branch changed; will check again on the next run.")
        return
    result = api("graphql", "--input", "-", data={
        "query": CREATE_COMMIT,
        "variables": {"input": {
            "branch": {"repositoryNameWithOwner": repo_name, "branchName": live["head"]["ref"]},
            "expectedHeadOid": head,
            "message": {"headline": HEADLINE},
            "fileChanges": {"additions": [{
                "path": PINS,
                "contents": base64.b64encode(new_pins).decode("ascii"),
            }]},
        }},
    })
    commit = result["data"]["createCommitOnBranch"]["commit"]["oid"]
    print(f"PR #{number}: refreshed active hashes in {commit}.")


def main():
    repo_name = os.environ["GITHUB_REPOSITORY"]
    repo_id = int(os.environ["GITHUB_REPOSITORY_ID"])
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo_name, re.ASCII):
        raise ValueError("expected a GitHub owner/repository")
    pages = api(f"repos/{repo_name}/pulls?state=open&base=main", "--paginate", "--slurp")
    pulls = [pull for page in pages for pull in page if native_pull(pull, repo_id)]
    if not pulls:
        print("No open native-build Dependabot pull requests.")
    failed = False
    for pull in pulls:
        try:
            refresh(repo_name, repo_id, pull)
        except (subprocess.CalledProcessError, KeyError, TypeError, ValueError) as exc:
            print(f"PR #{int(pull['number'])}: refresh failed ({exc}).")
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
