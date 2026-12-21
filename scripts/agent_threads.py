#!/usr/bin/env python3
"""Read and reply to inline review threads on a pull request (agent-delivery §4).

  list <pr> [--unresolved]
      Print one JSON line per review thread, in the order GitHub returns them: its `thread` id,
      `path`, `line`, `author` (of the first comment), `resolved` and `outdated` state,
      `reply_to` (the comment id to pass to `reply`), and every comment (`id`, `author`, `body`,
      `at`, `url`). --unresolved leaves out resolved threads.

  reply <pr> <comment-id> --body-file <file>
      Post the file's text (`-` for standard input) as a reply in the thread that contains
      that comment, and print the new reply as one JSON line. A comment that is not in one of the
      PR's threads posts nothing.

The helper only reads threads and adds replies. It never resolves a thread (the maintainer
does), and never edits or deletes a comment. It runs in the current repository's checkout and
uses the logged-in `gh`.

Usage: scripts/agent_threads.py list <pr> [--unresolved]
       scripts/agent_threads.py reply <pr> <comment-id> --body-file <file>
"""
import argparse
import json
import subprocess
import sys

COMMENT_FIELDS = "fullDatabaseId author { login } body createdAt url"
THREADS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 50, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id path line isResolved isOutdated
          comments(first: 100) {
            pageInfo { hasNextPage endCursor }
            nodes { %s }
          }
        }
      }
    }
  }
}
""" % COMMENT_FIELDS
COMMENTS_QUERY = """
query($thread: ID!, $after: String) {
  node(id: $thread) {
    ... on PullRequestReviewThread {
      comments(first: 100, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes { %s }
      }
    }
  }
}
""" % COMMENT_FIELDS


class ThreadError(Exception):
    """GitHub could not be read or written, or the request names nothing to act on."""


def gh(*args, stdin=None):
    result = subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True,
                            check=False)
    if result.returncode != 0:
        raise ThreadError(f"`gh {' '.join(args[:2])}` failed: {result.stderr.strip()}")
    return result.stdout


def graphql(query, **fields):
    args = ["api", "graphql", "-f", f"query={query}"]
    for key, value in fields.items():
        if value is not None:
            # -F types the PR number and fills {owner}/{repo}; -f keeps ids and cursors strings.
            args += ["-F" if key in ("owner", "name", "number") else "-f", f"{key}={value}"]
    return json.loads(gh(*args))["data"]


def comment_of(node):
    return {"id": int(node["fullDatabaseId"]), "author": (node.get("author") or {}).get("login"),
            "body": node.get("body") or "", "at": node.get("createdAt"), "url": node.get("url")}


def threads_of(number):
    after = None
    while True:
        pull = graphql(THREADS_QUERY, owner="{owner}", name="{repo}", number=number,
                       after=after)["repository"]["pullRequest"]
        if pull is None:
            raise ThreadError(f"pull request {number} not found")
        connection = pull["reviewThreads"]
        for node in connection["nodes"]:
            comments = node["comments"]
            nodes = list(comments["nodes"])
            while comments["pageInfo"]["hasNextPage"]:
                comments = graphql(COMMENTS_QUERY, thread=node["id"],
                                   after=comments["pageInfo"]["endCursor"])["node"]["comments"]
                nodes += comments["nodes"]
            listed = [comment_of(c) for c in nodes]
            yield {"pr": number, "thread": node["id"], "path": node["path"], "line": node["line"],
                   "author": listed[0]["author"] if listed else None,
                   "resolved": node["isResolved"], "outdated": node["isOutdated"],
                   "reply_to": listed[0]["id"] if listed else None, "comments": listed}
        if not connection["pageInfo"]["hasNextPage"]:
            return
        after = connection["pageInfo"]["endCursor"]


def list_threads(args):
    for item in threads_of(args.pr):
        if not (args.unresolved and item["resolved"]):
            print(json.dumps(item))


def reply(args):
    if args.body_file == "-":
        body = sys.stdin.read()
    else:
        try:
            with open(args.body_file, encoding="utf-8") as f:
                body = f.read()
        except OSError as error:
            raise ThreadError(f"cannot read --body-file: {error}") from error
    if not body.strip():
        raise ThreadError("the reply body is empty: nothing was posted")
    target = next((t for t in threads_of(args.pr)
                   if any(c["id"] == args.comment_id for c in t["comments"])), None)
    if target is None:
        raise ThreadError(f"comment {args.comment_id} is not in a review thread of pull "
                          f"request {args.pr}: nothing was posted")
    # GitHub takes replies on the thread's first comment only.
    endpoint = f"repos/{{owner}}/{{repo}}/pulls/{args.pr}/comments/{target['reply_to']}/replies"
    posted = json.loads(gh("api", "--method", "POST", endpoint, "--input", "-",
                           stdin=json.dumps({"body": body})))
    print(json.dumps({"pr": args.pr, "thread": target["thread"], "reply_to": target["reply_to"],
                      "id": posted["id"], "url": posted.get("html_url")}))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="print one JSON line per review thread")
    listing.add_argument("pr", type=int, help="pull request number")
    listing.add_argument("--unresolved", action="store_true", help="leave out resolved threads")
    listing.set_defaults(run=list_threads)
    replying = commands.add_parser("reply", help="reply in the thread of a comment")
    replying.add_argument("pr", type=int, help="pull request number")
    replying.add_argument("comment_id", type=int, help="id of a comment in the thread")
    replying.add_argument("--body-file", required=True, help="reply text, or - for stdin")
    replying.set_defaults(run=reply)
    args = parser.parse_args(argv)
    try:
        args.run(args)
    except ThreadError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
