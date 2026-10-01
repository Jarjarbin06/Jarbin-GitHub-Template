import json
import os
import sys
from datetime import datetime
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


GITHUB_API_URL = "https://api.github.com"
DISCORD_WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN")
GITHUB_EVENT_PATH = os.environ.get("GITHUB_EVENT_PATH")

MAX_FILES_DISPLAYED = 30
MAX_EMBED_DESCRIPTION = 4000

VERSION_FILE = os.environ.get("VERSION_FILE", "VERSION")


def fail(message: str) -> None:
    """Print an error and terminate the program."""
    print(f"ERROR: {message}", file=sys.stderr)
    sys.exit(1)


def load_event() -> dict:
    """Load the GitHub Actions event payload."""
    if not GITHUB_EVENT_PATH:
        fail("GITHUB_EVENT_PATH is not defined.")

    try:
        with open(GITHUB_EVENT_PATH, "r", encoding="utf-8") as file:
            return json.load(file)
    except (OSError, json.JSONDecodeError) as error:
        fail(f"Unable to read GitHub event: {error}")


def get_repo_version(path: str = VERSION_FILE) -> str | None:
    """Read the repository's VERSION file (e.g. 'v1.0.0'), if present."""
    try:
        with open(path, "r", encoding="utf-8") as file:
            version = file.read().strip()
    except OSError as error:
        print(
            f"WARNING: Unable to read '{path}': {error}. "
            "Continuing without a version.",
            file=sys.stderr,
        )
        return None

    return version or None


def github_request(endpoint: str) -> dict:
    """Perform an authenticated request to the GitHub API."""
    if not GITHUB_TOKEN:
        fail("GITHUB_TOKEN is not defined.")

    request = Request(
        f"{GITHUB_API_URL}{endpoint}",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )

    try:
        with urlopen(request) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")
        fail(
            f"GitHub API returned HTTP {error.code}: "
            f"{body}"
        )
    except URLError as error:
        fail(f"Unable to reach GitHub API: {error}")


def discord_request(payload: dict) -> None:
    """Send a JSON payload to the Discord webhook."""
    if not DISCORD_WEBHOOK_URL:
        fail("DISCORD_WEBHOOK_URL is not defined.")

    data = json.dumps(payload).encode("utf-8")

    request = Request(
        DISCORD_WEBHOOK_URL,
        data=data,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "GitHub-Discord-Webhook",
        },
        method="POST",
    )

    try:
        with urlopen(request) as response:
            if response.status not in (200, 204):
                fail(
                    f"Discord webhook returned HTTP "
                    f"{response.status}."
                )
    except HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")
        fail(
            f"Discord webhook returned HTTP {error.code}: "
            f"{body}"
        )
    except URLError as error:
        fail(f"Unable to reach Discord: {error}")


def get_branch(event: dict) -> str:
    """Extract the branch name from a push event."""
    ref = event.get("ref", "")

    if ref.startswith("refs/heads/"):
        return ref.removeprefix("refs/heads/")

    return ref


def get_commit(repository: str, sha: str) -> dict:
    """Retrieve a commit from GitHub."""
    return github_request(
        f"/repos/{repository}/commits/{sha}"
    )


def get_commit_changes(commit: dict) -> list[dict]:
    """Extract file changes from a GitHub commit."""
    return commit.get("files", [])


def format_file_change(file: dict) -> str:
    """Convert a GitHub file change into a diff-style line."""
    status = file.get("status")
    filename = file.get("filename", "unknown")

    if status == "added":
        return f"+ {filename}"

    if status == "modified":
        return f"~ {filename}"

    if status == "removed":
        return f"- {filename}"

    if status == "renamed":
        previous = file.get("previous_filename", "unknown")
        return f"→ {previous} → {filename}"

    return f"~ {filename}"


def collect_changes(commits: list[dict]) -> tuple[list[str], dict]:
    """Collect and count all file changes from the commits."""
    changes = []
    counts = {
        "added": 0,
        "modified": 0,
        "removed": 0,
    }

    for commit in commits:
        for file in get_commit_changes(commit):
            status = file.get("status")

            if status in counts:
                counts[status] += 1

            changes.append(format_file_change(file))

    return changes, counts


def build_changes_text(changes: list[str]) -> str:
    """Build the Discord diff block."""
    if not changes:
        return "```diff\nNo file changes available.\n```"

    displayed = changes[:MAX_FILES_DISPLAYED]
    remaining = len(changes) - len(displayed)

    lines = displayed.copy()

    if remaining > 0:
        lines.append(f"... {remaining} more files")

    text = "\n".join(lines)

    return f"```diff\n{text}\n```"


def timestamp_from_commit(commit: dict) -> int | None:
    """Get the Unix timestamp from a GitHub commit."""
    author = commit.get("commit", {}).get("author", {})
    date = author.get("date")

    if not date:
        return None

    try:
        parsed = datetime.fromisoformat(
            date.replace("Z", "+00:00")
        )
        return int(parsed.timestamp())
    except ValueError:
        return None


def build_commit_list(commits: list[dict]) -> str:
    """Build the commit list for the embed."""
    lines = []

    for commit in commits:
        sha = commit.get("sha", "")[:7]
        message = (
            commit.get("commit", {})
            .get("message", "")
            .splitlines()[0]
        )

        lines.append(f"`{sha}` {message}")

    return "\n".join(lines)


def build_embed(
    event: dict,
    commits: list[dict],
    changes: list[str],
    counts: dict,
    version: str | None,
) -> dict:
    """Build the Discord embed payload."""
    repository = event.get("repository", {})
    repository_name = repository.get("full_name", "Unknown repository")
    repository_url = repository.get(
        "html_url",
        f"https://github.com/{repository_name}",
    )

    branch = get_branch(event)

    first_commit = commits[0]
    last_commit = commits[-1]

    commit_data = last_commit.get("commit", {})
    author_data = commit_data.get("author", {})

    commit_message = (
        first_commit.get("commit", {})
        .get("message", "")
        .splitlines()[0]
        or "Git push"
    )

    author = (
        last_commit.get("author", {}) or {}
    ).get(
        "login",
        author_data.get("name", "Unknown"),
    )

    commit_sha = last_commit.get("sha", "")
    commit_url = last_commit.get(
        "html_url",
        f"{repository_url}/commit/{commit_sha}",
    )

    before = event.get("before", "")
    after = event.get("after", "")

    if before and after:
        diff_url = (
            f"{repository_url}/compare/"
            f"{before}...{after}"
        )
    else:
        diff_url = commit_url

    timestamp = timestamp_from_commit(last_commit)

    if timestamp is not None:
        date_text = f"<t:{timestamp}:F>"
    else:
        date_text = "Unknown"

    changes_text = build_changes_text(changes)

    version_text = version or "Unknown"

    description = (
        f"**{commit_message}**\n\n"
        f"📦 **Version**\n"
        f"`{version_text}`\n\n"
        f"🌿 **Branch**\n"
        f"`{branch}`\n\n"
        f"👤 **Author**\n"
        f"{author}\n\n"
        f"🕐 **Date**\n"
        f"{date_text}\n\n"
        f"🔗 **Commit**\n"
        f"`{commit_sha[:7]}`\n\n"
        f"**Changes**\n"
        f"{'─' * 55}\n"
        f"{changes_text}\n\n"
        f"📊 **{counts['added']}** added • "
        f"**{counts['modified']}** modified • "
        f"**{counts['removed']}** deleted"
    )

    if len(description) > MAX_EMBED_DESCRIPTION:
        description = description[:MAX_EMBED_DESCRIPTION - 30]
        description += "\n...\n*Changes truncated.*"

    title = f"GitHub • {repository_name}"

    if version:
        title += f" • {version}"

    embed = {
        "title": title,
        "url": commit_url,
        "description": description,
        "color": 0x24292F,
        "fields": [],
        "footer": {
            "text": (
                f"{repository_name} • "
                f"{version_text} • "
                f"{branch} • "
                f"{commit_sha[:7]}"
            ),
        },
    }

    if len(commits) > 1:
        embed["fields"].append({
            "name": f"Commits ({len(commits)})",
            "value": build_commit_list(commits),
            "inline": False,
        })

    embed["fields"].append({
        "name": "Links",
        "value": (
            f"[View commit]({commit_url}) • "
            f"[View diff]({diff_url})"
        ),
        "inline": False,
    })

    if timestamp is not None:
        embed["timestamp"] = (
            datetime.fromtimestamp(
                timestamp
            ).astimezone().isoformat()
        )

    return embed


def main() -> None:
    """Process the GitHub push and send the Discord embed."""
    event = load_event()

    if event.get("deleted"):
        print("Branch/tag deletion detected. Skipping.")
        return

    repository = event.get("repository", {}).get("full_name")
    event_commits = event.get("commits", [])

    if not repository:
        fail("Repository information is missing.")

    if not event_commits:
        print("No commits in push event. Skipping.")
        return

    version = get_repo_version()

    if version:
        print(f"Repository version: {version}")
    else:
        print("No VERSION file found; continuing without a version.")

    commits = []

    for event_commit in event_commits:
        sha = event_commit.get("id")

        if not sha:
            continue

        print(f"Fetching commit {sha}...")
        commits.append(
            get_commit(repository, sha)
        )

    if not commits:
        fail("Unable to retrieve any commits.")

    changes, counts = collect_changes(commits)

    embed = build_embed(
        event,
        commits,
        changes,
        counts,
        version,
    )

    payload = {
        "username": "GitHub",
        "embeds": [embed],
    }

    print(
        f"Sending {len(commits)} commit(s) "
        f"from {repository} to Discord..."
    )

    discord_request(payload)

    print("Discord notification sent successfully.")


if __name__ == "__main__":
    main()
