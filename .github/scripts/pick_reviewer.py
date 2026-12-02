#!/usr/bin/env python3
"""
Pick the least-loaded reviewer for a given slot, excluding given handles.

Pool YAML (`.github/reviewer-pool.yml`):

    reviewers_by_field:            # domain slot (per field)
      biology: [bob]
    reviewers_domain_backup:       # domain-slot fallback (unstaffed fields)
      - dave
    reviewers_technical:           # technical slot (+ last-resort domain fallback)
      - carol
    reviewers_final:               # final slot
      - eve

The `technical` slot/pool was previously named `general`; the old
`reviewers_general` key is still read as a fallback for backward compatibility.

Candidate set per role:

    --role domain --field F:
        reviewers_by_field[F]; if that list is empty, falls back to
        `reviewers_domain_backup`, then `reviewers_technical`.
    --role domain (no --field):
        `reviewers_domain_backup`, then `reviewers_technical`.
    --role technical:
        reviewers_technical
    --role final:
        reviewers_final

The candidate set is then filtered to remove excluded handles, and the
least-loaded reviewer (by active PR review requests and pending proposal assignments)
is printed to stdout. If the candidate set is empty, prints `EMPTY`.
"""

from __future__ import annotations

import argparse
import os
import sys


def candidates(data, role, field="", exclude=()):
    """Try each role pool in order, excluding the author and occupied slots first."""
    excluded = {name.casefold() for name in exclude}
    technical = data.get("reviewers_technical") or data.get("reviewers_general", [])
    pools = {
        "domain": [(data.get("reviewers_by_field") or {}).get(field, []),
                   data.get("reviewers_domain_backup", []), technical],
        "technical": [technical],
        "final": [data.get("reviewers_final", [])],
    }
    for pool in pools[role]:
        eligible = sorted({name.lower() for name in pool or [] if name} - excluded)
        if eligible:
            return eligible
    return []


def pending_record(history):
    return next((r for r in reversed(list(history)) if r["state"] in
                 {"submitted", "registered", "approved", "declined", "revision-requested"}), {})


def review_loads(repo, names):
    """Count native review requests and still-open human proposal assignments."""
    from proposal_review import api, items, records

    counts = dict.fromkeys(names, 0)
    # Fetch the outstanding review requests and the newest proposal comments for
    # 50 PRs at a time. Older proposal rounds only need pagination on busy PRs.
    owner, name = repo.split("/")
    query = """query($owner: String!, $name: String!, $endCursor: String) {
      repository(owner:$owner, name:$name) {
        pullRequests(states:OPEN, first:50, after:$endCursor) {
          pageInfo { hasNextPage endCursor }
          nodes { number isDraft
            reviewRequests(first:100) { nodes { requestedReviewer { ... on User { login } } } }
            comments(last:6) { pageInfo { hasPreviousPage }
              nodes { author { login __typename } body createdAt } }
          }
        }
      }
    }"""
    pages = api("graphql", "--paginate", "--slurp", "-f", f"query={query}",
                "-f", f"owner={owner}", "-f", f"name={name}")
    for page in pages:
        for pr in page["data"]["repository"]["pullRequests"]["nodes"]:
            requests = pr["reviewRequests"]["nodes"]
            assigned = {(r["requestedReviewer"] or {}).get("login", "").lower() for r in requests}
            if pr["isDraft"]:
                tail = pr["comments"]
                comments = [{"user": {"login": "github-actions[bot]" if (c["author"] or {}).get("__typename") == "Bot" and (c["author"] or {}).get("login") == "github-actions"
                                      else (c["author"] or {}).get("login", "")},
                             "body": c["body"], "created_at": c["createdAt"]} for c in tail["nodes"]]
                last = pending_record(records(comments))
                if not last and tail["pageInfo"]["hasPreviousPage"]:
                    last = pending_record(records(items(f"repos/{repo}/issues/{pr['number']}/comments")))
                if last.get("state") == "submitted":
                    assigned.add(last["reviewer"].lower())
            for login in counts.keys() & assigned:
                counts[login] += 1
    return counts


def least_loaded(repo, eligible):
    if len(eligible) < 2:
        return next(iter(eligible), "")
    counts = review_loads(repo, eligible)
    return min(eligible, key=lambda name: (counts[name], name))


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--config", required=True, help="Path to pool YAML.")
    p.add_argument("--repo", required=True, help="owner/name.")
    p.add_argument("--role", required=True,
                   choices=["domain", "technical", "final"],
                   help="Reviewer slot to fill.")
    p.add_argument("--field", default="",
                   help="Task field (only meaningful for --role domain).")
    p.add_argument("--exclude", action="append", default=[],
                   help="Handle to exclude (repeatable).")
    p.add_argument("--member",
                   help="Membership check: print MEMBER if this handle is in "
                        "the role's candidate pool (respecting the domain "
                        "field-fallback chain), else NOTMEMBER. Does not pick.")
    args = p.parse_args()

    if not os.path.exists(args.config):
        print("NOTMEMBER" if args.member else "EMPTY")
        return 0

    import yaml
    with open(args.config) as stream:
        pool = candidates(yaml.safe_load(stream), args.role, args.field, args.exclude)
    if args.member:
        print("MEMBER" if args.member.lower() in pool else "NOTMEMBER")
    else:
        print(least_loaded(args.repo, pool) or "EMPTY")
    return 0


if __name__ == "__main__":
    sys.exit(main())
