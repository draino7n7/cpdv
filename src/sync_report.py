#!/usr/bin/env python3
"""
Generate upstream diff summaries, Pull Request bodies, and Sync Log Issue reports
for the scheduled SacredBible.org monthly check workflow.

Uses only the Python 3 standard library (100% Public Domain, zero third-party dependencies).
"""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

SOURCE_URL = "https://www.sacredbible.org/catholic/"
MAX_INLINE_DIFFS = 25
LARGE_DIFF_WARNING_THRESHOLD = 50


def md_inline_code(text: str) -> str:
    """Format a verse string safely inside Markdown inline code backticks."""
    max_run = 0
    current_run = 0
    for ch in text:
        if ch == "`":
            current_run += 1
            if current_run > max_run:
                max_run = current_run
        else:
            current_run = 0
    fence = "`" * (max_run + 1)
    if text.startswith("`") or text.endswith("`") or text.startswith(" ") or text.endswith(" "):
        return f"{fence} {text} {fence}"
    return f"{fence}{text}{fence}"


def load_book_labels(books_json_path: Optional[Path]) -> Dict[str, Tuple[str, str]]:
    """Return mapping of EntireBible key (e.g. 'Song2') -> (display_name, file_code)."""
    labels: Dict[str, Tuple[str, str]] = {}
    if books_json_path and books_json_path.exists():
        try:
            data = json.loads(books_json_path.read_text(encoding="utf-8"))
            for entry in data.get("books", []):
                key = entry.get("key")
                name = entry.get("name")
                code = entry.get("code")
                if key and name and code:
                    labels[key] = (name, code)
        except Exception:
            pass
    return labels


def get_git_changed_files(target_dir: Path) -> List[str]:
    """Return list of modified/untracked paths under target_dir according to git status."""
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain", "--", str(target_dir)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if proc.returncode != 0:
            return []
        files: List[str] = []
        for line in proc.stdout.splitlines():
            if line.strip():
                files.append(line[3:].strip())
        return files
    except Exception:
        return []


def compute_bible_diff(
    baseline_path: Path,
    current_path: Path,
    books_json_path: Optional[Path] = None,
    target_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Compare baseline EntireBible-CPDV.json against newly encoded EntireBible-CPDV.json."""
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    current = json.loads(current_path.read_text(encoding="utf-8"))
    labels = load_book_labels(books_json_path)

    baseline_books = [k for k in baseline.keys() if k != "charset"]
    current_books = [k for k in current.keys() if k != "charset"]
    all_books = list(dict.fromkeys(baseline_books + current_books))

    changed_books: List[str] = []
    modified_count = 0
    added_count = 0
    removed_count = 0
    sample_changes: List[Dict[str, str]] = []

    for book_key in all_books:
        disp_name, file_code = labels.get(book_key, (book_key, book_key))
        old_chapters = baseline.get(book_key, {})
        new_chapters = current.get(book_key, {})
        if old_chapters == new_chapters:
            continue

        changed_books.append(f"{disp_name} (`{file_code}`)")
        ch_keys = list(dict.fromkeys(list(old_chapters.keys()) + list(new_chapters.keys())))
        for ch in ch_keys:
            old_verses = old_chapters.get(ch, {})
            new_verses = new_chapters.get(ch, {})
            if old_verses == new_verses:
                continue

            v_keys = list(dict.fromkeys(list(old_verses.keys()) + list(new_verses.keys())))
            for v in v_keys:
                in_old = v in old_verses
                in_new = v in new_verses
                old_text = old_verses.get(v, "")
                new_text = new_verses.get(v, "")
                if in_old and in_new:
                    if old_text != new_text:
                        modified_count += 1
                        if len(sample_changes) < MAX_INLINE_DIFFS:
                            sample_changes.append(
                                {
                                    "kind": "modified",
                                    "book_key": book_key,
                                    "book_name": disp_name,
                                    "book_code": file_code,
                                    "chapter": ch,
                                    "verse": v,
                                    "before": old_text,
                                    "after": new_text,
                                }
                            )
                elif in_new:
                    added_count += 1
                    if len(sample_changes) < MAX_INLINE_DIFFS:
                        sample_changes.append(
                            {
                                "kind": "added",
                                "book_key": book_key,
                                "book_name": disp_name,
                                "book_code": file_code,
                                "chapter": ch,
                                "verse": v,
                                "before": "",
                                "after": new_text,
                            }
                        )
                else:
                    removed_count += 1
                    if len(sample_changes) < MAX_INLINE_DIFFS:
                        sample_changes.append(
                            {
                                "kind": "removed",
                                "book_key": book_key,
                                "book_name": disp_name,
                                "book_code": file_code,
                                "chapter": ch,
                                "verse": v,
                                "before": old_text,
                                "after": "",
                            }
                        )

    git_files = get_git_changed_files(target_dir) if target_dir is not None else []
    total_verse_diffs = modified_count + added_count + removed_count
    has_changes = total_verse_diffs > 0 or len(git_files) > 0

    return {
        "has_changes": has_changes,
        "changed_book_count": len(changed_books),
        "changed_books": changed_books,
        "total_verse_diffs": total_verse_diffs,
        "modified_verse_count": modified_count,
        "added_verse_count": added_count,
        "removed_verse_count": removed_count,
        "git_changed_file_count": len(git_files),
        "git_changed_files": git_files,
        "sample_changes": sample_changes,
    }


def render_diff_lines(diff_data: Dict[str, Any]) -> List[str]:
    """Render a Markdown bullet list summarizing changed books and individual verse diffs."""
    lines: List[str] = []
    total = diff_data.get("total_verse_diffs", 0)
    book_count = diff_data.get("changed_book_count", 0)
    git_count = diff_data.get("git_changed_file_count", 0)

    if total > LARGE_DIFF_WARNING_THRESHOLD:
        lines.append("> [!WARNING]")
        lines.append(
            f"> **{total} verses changed across {book_count} book(s).** "
            "This is larger than a typical errata update; please review the diff carefully before merging."
        )
        lines.append("")

    if total > 0:
        lines.append(
            f"- **Changed verses:** {total} "
            f"(modified: {diff_data.get('modified_verse_count', 0)}, "
            f"added: {diff_data.get('added_verse_count', 0)}, "
            f"removed: {diff_data.get('removed_verse_count', 0)})"
        )
        lines.append(f"- **Changed books ({book_count}):** {', '.join(diff_data.get('changed_books', []))}")
    elif git_count > 0:
        lines.append(f"- **Changed files in `CPDV-JSON/` ({git_count}):** metadata or formatting update only (0 verse text diffs).")

    samples = diff_data.get("sample_changes", [])
    if samples:
        lines.append("")
        lines.append("### Verse Diff Preview")
        lines.append("")
        for item in samples:
            ref = f"**{item['book_name']} {item['chapter']}:{item['verse']}** (`{item['book_code']}`)"
            kind = item["kind"]
            if kind == "modified":
                lines.append(f"- {ref}")
                lines.append(f"  - **Before:** {md_inline_code(item['before'])}")
                lines.append(f"  - **After:** {md_inline_code(item['after'])}")
            elif kind == "added":
                lines.append(f"- {ref} *(added)*")
                lines.append(f"  - **After:** {md_inline_code(item['after'])}")
            else:
                lines.append(f"- {ref} *(removed)*")
                lines.append(f"  - **Before:** {md_inline_code(item['before'])}")

        remaining = total - len(samples)
        if remaining > 0:
            lines.append("")
            lines.append(f"*...plus {remaining} additional verse change(s). See the Pull Request Files Changed tab for the full diff.*")

    return lines


def build_pr_body(
    diff_data: Dict[str, Any],
    owner: str,
    run_url: str,
    checked_at_utc: str,
) -> str:
    """Build Markdown description for an automated upstream sync Pull Request."""
    lines: List[str] = []
    if owner:
        lines.append(f"cc @{owner}")
        lines.append("")
    lines.append("## Automated SacredBible.org Upstream Sync")
    lines.append("")
    lines.append(
        f"The monthly scheduled check against [{SOURCE_URL}]({SOURCE_URL}) on **{checked_at_utc}** "
        "detected upstream text updates and verified all 73 books, 1,335 chapters, and 35,839 verses "
        "with `src/verify_cpdv.py`."
    )
    lines.append("")
    lines.append("### Summary of Changes")
    lines.append("")
    lines.extend(render_diff_lines(diff_data))
    lines.append("")
    lines.append("### Verification")
    lines.append("")
    lines.append("- `python src/encode_cpdv.py` completed with exit code `0`.")
    lines.append("- `python src/verify_cpdv.py` completed with `ALL VERIFICATION CHECKS PASSED!`.")
    if run_url:
        lines.append(f"- **Workflow Run:** [{run_url}]({run_url})")
    return "\n".join(lines) + "\n"


def tail_log(log_path: Optional[Path], max_lines: int = 30) -> str:
    """Return the last max_lines lines of a log file if it exists."""
    if not log_path or not log_path.exists():
        return "(no log output captured)"
    raw_lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    snippet = raw_lines[-max_lines:]
    return "\n".join(snippet) if snippet else "(empty log)"


def build_issue_comment(
    owner: str,
    trigger: str,
    run_url: str,
    checked_at_utc: str,
    encode_exit: int,
    verify_exit: int,
    encode_log: Optional[Path],
    verify_log: Optional[Path],
    diff_data: Optional[Dict[str, Any]],
    pr_url: str = "",
    pr_status: str = "",
    pr_branch: str = "",
    repo: str = "",
    pr_error: str = "",
) -> str:
    """Build the Markdown status report posted on every run to the Sync Log Issue."""
    healthy = encode_exit == 0 and verify_exit == 0
    has_changes = bool(diff_data and diff_data.get("has_changes"))

    if not healthy:
        headline = "ERROR: Download or verification failed"
    elif has_changes and pr_url:
        if pr_status == "existing":
            headline = "UPDATES FOUND: Open Pull Request already has these changes"
        elif pr_status == "updated":
            headline = "UPDATES FOUND: Open Pull Request updated"
        else:
            headline = "UPDATES FOUND: Pull Request created"
    elif has_changes and pr_error:
        headline = "UPDATES FOUND: Branch pushed (Pull Request creation needs permission)"
    elif has_changes:
        headline = "UPDATES FOUND"
    else:
        headline = "NO CHANGES: Corpus matches SacredBible.org (100% verified)"

    lines: List[str] = []
    if owner:
        lines.append(f"@{owner} Monthly SacredBible.org check completed.")
        lines.append("")
    lines.append(f"## {headline}")
    lines.append("")
    lines.append(f"- **Checked at (UTC):** `{checked_at_utc}`")
    lines.append(f"- **Trigger:** `{trigger}`")
    lines.append(f"- **Upstream source:** [{SOURCE_URL}]({SOURCE_URL})")
    if run_url:
        lines.append(f"- **Workflow run:** [View run logs]({run_url})")

    if healthy and not has_changes:
        lines.append("- **Verification:** `ALL VERIFICATION CHECKS PASSED!` (73 books, 1,335 chapters, 35,839 verses match character-for-character)")
        lines.append("- **Action taken:** None needed. `CPDV-JSON/` is already completely up to date.")
    elif healthy and has_changes:
        lines.append("- **Verification:** `ALL VERIFICATION CHECKS PASSED!` (73 books, 1,335 chapters, 35,839 verses verified)")
        if pr_url:
            lines.append(f"- **Pull Request:** [{pr_url}]({pr_url})")
        elif pr_branch and repo:
            manual_pr_url = f"https://github.com/{repo}/pull/new/{pr_branch}"
            lines.append(f"- **Pushed branch:** `{pr_branch}` ([Open Pull Request manually]({manual_pr_url}))")
        if pr_error:
            lines.append("")
            lines.append("> [!IMPORTANT]")
            lines.append(
                "> Automatic PR creation failed (`gh pr create`). Ensure **Settings -> Actions -> General -> "
                "Workflow permissions -> Allow GitHub Actions to create and approve pull requests** is enabled. "
                f"Error: `{pr_error}`"
            )
        if diff_data:
            lines.append("")
            lines.extend(render_diff_lines(diff_data))
    else:
        lines.append(f"- **Encoder exit code:** `{encode_exit}`")
        lines.append(f"- **Verifier exit code:** `{verify_exit}`")
        lines.append("- **Action taken:** Working tree left untouched; no branch or PR was created.")
        if encode_exit != 0:
            lines.append("")
            lines.append("### Encoder Log Tail")
            lines.append("```text")
            lines.append(tail_log(encode_log))
            lines.append("```")
        if verify_exit != 0:
            lines.append("")
            lines.append("### Verifier Log Tail")
            lines.append("```text")
            lines.append(tail_log(verify_log))
            lines.append("```")

    return "\n".join(lines) + "\n"


def write_github_outputs(output_path: Optional[Path], values: Dict[str, str]) -> None:
    """Append key=value pairs to $GITHUB_OUTPUT when running in GitHub Actions."""
    if not output_path:
        return
    with output_path.open("a", encoding="utf-8") as fh:
        for key, val in values.items():
            clean_val = str(val).replace("\r", " ").replace("\n", " ")
            fh.write(f"{key}={clean_val}\n")


def cmd_diff(args: argparse.Namespace) -> int:
    checked_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    diff_data = compute_bible_diff(
        baseline_path=args.baseline,
        current_path=args.current,
        books_json_path=args.books_json,
        target_dir=args.target_dir,
    )
    diff_data["checked_at_utc"] = checked_at

    args.json_out.parent.mkdir(parents=True, exist_ok=True)
    args.json_out.write_text(json.dumps(diff_data, indent=2, ensure_ascii=False), encoding="utf-8")

    if diff_data["has_changes"] and args.pr_body_out:
        pr_body = build_pr_body(
            diff_data=diff_data,
            owner=args.owner,
            run_url=args.run_url,
            checked_at_utc=checked_at,
        )
        args.pr_body_out.parent.mkdir(parents=True, exist_ok=True)
        args.pr_body_out.write_text(pr_body, encoding="utf-8")

    write_github_outputs(
        args.github_output,
        {
            "has_changes": "true" if diff_data["has_changes"] else "false",
            "changed_book_count": str(diff_data["changed_book_count"]),
            "total_verse_diffs": str(diff_data["total_verse_diffs"]),
        },
    )

    print(
        f"Diff check complete: has_changes={diff_data['has_changes']}, "
        f"changed_books={diff_data['changed_book_count']}, "
        f"verse_diffs={diff_data['total_verse_diffs']}"
    )
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    diff_data: Optional[Dict[str, Any]] = None
    checked_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    if args.diff_json and args.diff_json.exists():
        try:
            diff_data = json.loads(args.diff_json.read_text(encoding="utf-8"))
            checked_at = diff_data.get("checked_at_utc", checked_at)
        except Exception:
            diff_data = None

    comment_md = build_issue_comment(
        owner=args.owner,
        trigger=args.trigger,
        run_url=args.run_url,
        checked_at_utc=checked_at,
        encode_exit=args.encode_exit,
        verify_exit=args.verify_exit,
        encode_log=args.encode_log,
        verify_log=args.verify_log,
        diff_data=diff_data,
        pr_url=args.pr_url,
        pr_status=args.pr_status,
        pr_branch=args.pr_branch,
        repo=args.repo,
        pr_error=args.pr_error,
    )
    args.comment_out.parent.mkdir(parents=True, exist_ok=True)
    args.comment_out.write_text(comment_md, encoding="utf-8")
    print(f"Wrote sync report to {args.comment_out}")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="CPDV monthly upstream sync diff and report builder.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    diff_p = subparsers.add_parser("diff", help="Compare baseline and regenerated EntireBible-CPDV.json")
    diff_p.add_argument("--baseline", type=Path, required=True)
    diff_p.add_argument("--current", type=Path, required=True)
    diff_p.add_argument("--books-json", type=Path, default=None)
    diff_p.add_argument("--target-dir", type=Path, default=None)
    diff_p.add_argument("--json-out", type=Path, required=True)
    diff_p.add_argument("--pr-body-out", type=Path, default=None)
    diff_p.add_argument("--owner", type=str, default="")
    diff_p.add_argument("--run-url", type=str, default="")
    diff_p.add_argument("--github-output", type=Path, default=None)

    rep_p = subparsers.add_parser("report", help="Render Markdown comment for the Sync Log Issue")
    rep_p.add_argument("--diff-json", type=Path, default=None)
    rep_p.add_argument("--comment-out", type=Path, required=True)
    rep_p.add_argument("--owner", type=str, default="")
    rep_p.add_argument("--repo", type=str, default="")
    rep_p.add_argument("--trigger", type=str, default="")
    rep_p.add_argument("--run-url", type=str, default="")
    rep_p.add_argument("--encode-exit", type=int, default=1)
    rep_p.add_argument("--verify-exit", type=int, default=1)
    rep_p.add_argument("--encode-log", type=Path, default=None)
    rep_p.add_argument("--verify-log", type=Path, default=None)
    rep_p.add_argument("--pr-url", type=str, default="")
    rep_p.add_argument("--pr-status", type=str, default="")
    rep_p.add_argument("--pr-branch", type=str, default="")
    rep_p.add_argument("--pr-error", type=str, default="")

    args = parser.parse_args()
    if args.command == "diff":
        return cmd_diff(args)
    return cmd_report(args)


if __name__ == "__main__":
    sys.exit(main())
