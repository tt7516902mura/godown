#!/usr/bin/env python3
from __future__ import annotations

import argparse
import getpass
import hashlib
import os
import re
import shutil
import sys
import tempfile
import time
import unicodedata
import zipfile
from pathlib import Path

import requests


API_BASE = "https://api.gofile.io"
USER_AGENT = "Mozilla/5.0"
WT_SALT = "12af056dacea0b"

CHUNK_SIZE = 1 << 16

DOWNLOAD_WEIGHT = 85


class PasswordRequiredError(RuntimeError):
    pass


def sanitize_zip_name(name: str | None, fallback: str) -> str:
    name = (name or "").strip()
    if name.lower().endswith(".zip"):
        name = name[:-4]
    name = re.sub(r'[\\/:*?"<>|]', "_", name).strip().rstrip(". ")
    name = name[:150]
    return name or fallback


def safe_segment(name: str, fallback: str = "file") -> str:
    name = re.sub(r"[\\/\x00]", "_", str(name or ""))
    return fallback if name.strip() in ("", ".", "..") else name


def unique_path(dest_dir: str, name: str, used: set) -> str:
    stem, ext = os.path.splitext(name)
    candidate = name
    count = 0
    while os.path.join(dest_dir, candidate).casefold() in used:
        count += 1
        candidate = f"{stem} ({count}){ext}"
    path = os.path.join(dest_dir, candidate)
    used.add(path.casefold())
    return path


def format_bytes(n) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{int(n)} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def extract_content_id(url_or_id: str) -> str:
    if "gofile.io/d/" in url_or_id:
        return url_or_id.split("gofile.io/d/")[-1].split("?")[0].split("/")[0]
    return url_or_id.rstrip("/").split("/")[-1]


def generate_website_token(user_agent: str, account_token: str) -> str:
    time_slot = int(time.time()) // 14400
    raw = f"{user_agent}::en-US::{account_token}::{time_slot}::{WT_SALT}"
    return hashlib.sha256(raw.encode()).hexdigest()


def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(
        {
            "Accept-Encoding": "gzip",
            "User-Agent": USER_AGENT,
            "Connection": "keep-alive",
            "Accept": "*/*",
            "Origin": "https://gofile.io",
            "Referer": "https://gofile.io/",
        }
    )
    return s


def get_guest_token(session: requests.Session) -> str:
    wt = generate_website_token(USER_AGENT, "")
    r = session.post(
        f"{API_BASE}/accounts", headers={"X-Website-Token": wt, "X-BL": "en-US"}, timeout=15
    )
    r.raise_for_status()
    data = r.json()
    if data.get("status") != "ok":
        raise RuntimeError(f"Failed to create guest account: {data}")
    token = data["data"]["token"]
    session.headers.update({"Authorization": f"Bearer {token}"})
    return token


def get_content(session, content_id, account_token, password_hash=None):
    wt = generate_website_token(USER_AGENT, account_token)
    url = f"{API_BASE}/contents/{content_id}?cache=true&sortField=createTime&sortDirection=1"
    if password_hash:
        url += f"&password={password_hash}"
    r = session.get(url, headers={"X-Website-Token": wt, "X-BL": "en-US"}, timeout=20)
    r.raise_for_status()
    data = r.json()
    if data.get("status") != "ok":
        raise RuntimeError(f"Failed to fetch content: {data}")
    content = data["data"]
    if "passwordStatus" in content and content["passwordStatus"] != "passwordOk":
        raise PasswordRequiredError()
    return content


def download_file(session: requests.Session, url: str, dest_path: str, on_chunk=None):
    with session.get(url, stream=True, timeout=60) as r:
        r.raise_for_status()
        with open(dest_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=CHUNK_SIZE):
                f.write(chunk)
                if on_chunk:
                    on_chunk(len(chunk))


def _append_file(node: dict, rel_dir: str, files: list):
    files.append(
        {
            "id": node["id"],
            "name": node["name"],
            "size": node.get("size", 0),
            "mimetype": node.get("mimetype", ""),
            "thumbnail": node.get("thumbnail"),
            "link": node["link"],
            "rel_dir": rel_dir,
        }
    )


def _collect_files(session, node, account_token, password_hash, rel_dir, files):
    for child_id, child in node.get("children", {}).items():
        if child.get("type") == "folder":
            child_full = get_content(session, child_id, account_token, password_hash)
            sub_rel = os.path.join(rel_dir, child.get("name", child_id))
            _collect_files(session, child_full, account_token, password_hash, sub_rel, files)
        else:
            _append_file(child, rel_dir, files)


def build_file_list(session, content, account_token, password_hash):
    root_name = content.get("name", content.get("id"))
    files: list = []
    if content.get("type") == "folder":
        for child_id, child in content.get("children", {}).items():
            if child.get("type") == "folder":
                child_full = get_content(session, child_id, account_token, password_hash)
                sub_rel = child.get("name", child_id)
                _collect_files(session, child_full, account_token, password_hash, sub_rel, files)
            else:
                _append_file(child, "", files)
    else:
        _append_file(content, "", files)
    return root_name, files


def fetch_listing(url: str, password: str | None = None):
    content_id = extract_content_id(url)
    password_hash = hashlib.sha256(password.encode()).hexdigest() if password else None

    session = make_session()
    account_token = get_guest_token(session)
    content = get_content(session, content_id, account_token, password_hash)
    root_name, files = build_file_list(session, content, account_token, password_hash)
    return session, content_id, root_name, files


def new_progress(files: list) -> dict:
    return {
        "phase": "downloading",
        "downloaded": 0,
        "total": sum(int(f.get("size") or 0) for f in files),
        "zipped": 0,
        "zip_total": 0,
        "files_done": 0,
        "files_total": len(files),
        "file_index": 0,
    }


def progress_percent(p: dict) -> int:
    if p["phase"] == "done":
        return 100

    if p["phase"] == "zipping":
        fraction = p["zipped"] / p["zip_total"] if p["zip_total"] else 1.0
        return min(99, DOWNLOAD_WEIGHT + int((100 - DOWNLOAD_WEIGHT) * min(fraction, 1.0)))

    if p["total"] > 0:
        fraction = p["downloaded"] / p["total"]
    else:
        fraction = p["files_done"] / max(p["files_total"], 1)
    return min(DOWNLOAD_WEIGHT, int(DOWNLOAD_WEIGHT * min(fraction, 1.0)))


def add_file_to_zip(zf: zipfile.ZipFile, path: str, arcname: str, on_chunk, compress: bool = True):
    info = zipfile.ZipInfo.from_file(path, arcname)
    info.compress_type = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
    with open(path, "rb") as src, zf.open(info, "w") as dst:
        while True:
            chunk = src.read(CHUNK_SIZE)
            if not chunk:
                break
            dst.write(chunk)
            on_chunk(len(chunk))


def pack_files(
    session: requests.Session,
    files: list,
    root_name: str,
    zip_path: str,
    *,
    compress: bool = True,
    log=lambda msg: None,
    set_progress=lambda **fields: None,
    add_progress=lambda field, amount: None,
):
    with tempfile.TemporaryDirectory() as tmp_root:
        target_dir = os.path.join(tmp_root, safe_segment(root_name, "download"))
        os.makedirs(target_dir, exist_ok=True)

        used: set = set()
        saved: list = []

        for index, f in enumerate(files, start=1):
            rel_parts = [safe_segment(part, "folder") for part in Path(f["rel_dir"]).parts]
            dest_dir = os.path.join(target_dir, *rel_parts)
            os.makedirs(dest_dir, exist_ok=True)
            dest = unique_path(dest_dir, safe_segment(f["name"]), used)

            set_progress(file_index=index)
            log(f"Downloading: {f['name']}")
            download_file(session, f["link"], dest, lambda n: add_progress("downloaded", n))
            saved.append(dest)
            set_progress(files_done=index)

        set_progress(phase="zipping", zip_total=sum(os.path.getsize(p) for p in saved))
        log("Creating ZIP...")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED) as zf:
            for path in saved:
                add_file_to_zip(
                    zf, path, os.path.relpath(path, target_dir), lambda n: add_progress("zipped", n), compress
                )


VERSION = "1.0"
BAR_WIDTH = 24
LABEL_WIDTH = 14


ANSI = {"green": "92", "cyan": "96", "yellow": "93", "red": "91", "dim": "90", "white": "97"}
ansi_enabled = False
color_enabled = False


def setup_color(disabled: bool):
    global ansi_enabled, color_enabled
    ansi_enabled = sys.stdout.isatty() and os.environ.get("TERM") != "dumb"
    color_enabled = ansi_enabled and not disabled and not os.environ.get("NO_COLOR")
    if ansi_enabled and os.name == "nt":
        os.system("")


def paint(text: str, color: str | None = None, bold: bool = False) -> str:
    if not color_enabled or (color is None and not bold):
        return text
    codes = ([ANSI[color]] if color else []) + (["1"] if bold else [])
    return f"\033[{';'.join(codes)}m{text}\033[0m"


def rule_width() -> int:
    return min(shutil.get_terminal_size((80, 20)).columns - 1, 64)


def print_header():
    print(paint(f"GODOWN  /  GOFILE TERMINAL  v{VERSION}", "green", bold=True))
    print(paint("-" * rule_width(), "dim"))


def fmt_row(label: str, value: str, color: str | None = None, bold: bool = False) -> str:
    return f"{paint(label.ljust(LABEL_WIDTH), 'white')}{paint(value, color, bold)}"


def row(label: str, value: str, color: str | None = None, bold: bool = False):
    print(fmt_row(label, value, color, bold))


def status(text: str, color: str = "yellow"):
    row("STATUS", text, color, bold=True)


def prompt_parts(label: str) -> tuple:
    return f"{paint(label, 'green', bold=True)} {paint('>', 'green')} ", f"{label} > "


def prompt(label: str) -> str:
    sys.stdout.write(prompt_parts(label)[0])
    sys.stdout.flush()
    try:
        return input().strip()
    except EOFError:
        raise SystemExit("\nNo input.")


def fail(message: str) -> int:
    print(paint(f"Error: {message}", "red"))
    return 1


def display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def screen_lines(text: str) -> int:
    plain = re.sub(r"\033\[[0-9;]*m", "", text)
    columns = shutil.get_terminal_size((80, 20)).columns
    return max(1, -(-display_width(plain) // columns))


class Block:
    def __init__(self):
        self.count = 0

    def line(self, text: str = ""):
        print(text)
        self.count += screen_lines(text)

    def ask(self, colored_prompt: str, plain_prompt: str) -> str:
        sys.stdout.write(colored_prompt)
        sys.stdout.flush()
        try:
            answer = input()
        except EOFError:
            raise SystemExit("\nNo input.")
        self.count += screen_lines(plain_prompt + answer)
        return answer.strip()

    def erase(self) -> bool:
        rows = shutil.get_terminal_size((80, 20)).lines
        possible = ansi_enabled and self.count < rows - 1
        if possible:
            sys.stdout.write(f"\033[{self.count}A\033[J")
            sys.stdout.flush()
        self.count = 0
        return possible


def display_path(f: dict) -> str:
    return f"{f['rel_dir'].replace(os.sep, '/')}/{f['name']}" if f["rel_dir"] else f["name"]


def natural_key(text: str) -> list:
    return [int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", text)]


def sort_files(files: list, key: str | None, reverse: bool) -> list:
    if key is None:
        return list(files)
    by_name = sorted(files, key=lambda f: natural_key(display_path(f)), reverse=(key == "name" and reverse))
    if key == "name":
        return by_name
    return sorted(by_name, key=lambda f: f["size"] or 0, reverse=not reverse)


def sort_description(key: str | None, reverse: bool) -> str:
    if key == "name":
        return "Name, Z-A" if reverse else "Name, A-Z"
    if key == "size":
        return "Size, smallest first" if reverse else "Size, largest first"
    return "As listed by gofile"


def print_listing(files: list, block: Block):
    columns = shutil.get_terminal_size((80, 20)).columns
    num_width = max(len(str(len(files))), 2)
    room = columns - num_width - 9 - 6

    block.line()
    block.line(paint(f"  {'NO'.rjust(num_width)}  {'SIZE'.rjust(9)}  NAME", "dim"))
    block.line(paint("  " + "-" * (rule_width() - 2), "dim"))
    for i, f in enumerate(files, start=1):
        name = display_path(f)
        if len(name) > room > 10:
            name = name[: room - 3] + "..."
        block.line(f"  {paint(str(i).rjust(num_width), 'cyan')}  {format_bytes(f['size']).rjust(9)}  {name}")
    block.line()


def parse_selection(text: str, count: int) -> list:
    chosen = set()
    for part in re.split(r"[,\s]+", text.strip()):
        if not part:
            continue
        match = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not match:
            raise ValueError(f"'{part}' is not a number or a range like 3-6")
        first = int(match.group(1))
        last = int(match.group(2) or first)
        if first > last:
            first, last = last, first
        if first < 1 or last > count:
            raise ValueError(f"Choose numbers between 1 and {count}")
        chosen.update(range(first - 1, last))
    if not chosen:
        raise ValueError("Nothing selected")
    return sorted(chosen)


def ask_selection(count: int, block: Block) -> list | str:
    block.line(paint("Pick files by number, e.g. 1,3,5-8. Press ENTER for all.", "dim"))
    block.line(paint("Type name or size to sort the list (type it again to reverse).", "dim"))
    while True:
        answer = block.ask(*prompt_parts("SELECT")).lower()
        if answer in ("name", "size"):
            return answer
        if answer in ("", "a", "all"):
            return list(range(count))
        try:
            return parse_selection(answer, count)
        except ValueError as e:
            block.line(paint(f"  {e}", "red"))


class ProgressDisplay:
    def __init__(self, files: list):
        self.files = files
        self.state = new_progress(files)
        self.tty = sys.stdout.isatty()
        self.last_draw = 0.0
        self.last_logged_tens = -1
        self.last_len = 0
        try:
            "█░".encode(sys.stdout.encoding or "ascii")
            self.full, self.empty = "█", "░"
        except (UnicodeEncodeError, LookupError):
            self.full, self.empty = "#", "-"

    def log(self, message: str):
        if not self.tty:
            print(message, flush=True)

    def set_progress(self, **fields):
        self.state.update(fields)
        self.draw(force=True)

    def add_progress(self, field: str, amount: int):
        self.state[field] += amount
        self.draw()

    def finish(self):
        self.state["phase"] = "done"
        self.draw(force=True)
        if self.tty:
            print()

    def abort(self):
        if self.tty and self.last_len:
            print()

    def detail(self) -> str:
        s = self.state
        if s["phase"] == "zipping":
            dots = "." * (1 + int(time.monotonic() * 3) % 3)
            return "Creating ZIP" + dots.ljust(3)
        if s["phase"] == "done":
            return "Done"
        index = s["file_index"]
        name = display_path(self.files[index - 1]) if index else ""
        sizes = f"{format_bytes(s['downloaded'])} / {format_bytes(s['total'])}"
        return f"Downloading {index}/{s['files_total']}  {sizes}  {name}".rstrip()

    def draw(self, force: bool = False):
        percent = progress_percent(self.state)

        if not self.tty:
            if percent // 10 > self.last_logged_tens:
                self.last_logged_tens = percent // 10
                print(f"{percent}%", flush=True)
            return

        now = time.monotonic()
        if not force and now - self.last_draw < 0.1:
            return
        self.last_draw = now

        percent_text = f"{percent:>3}%"
        filled = BAR_WIDTH * percent // 100
        columns = shutil.get_terminal_size((80, 20)).columns
        room = columns - 1 - len(percent_text) - 1 - BAR_WIDTH - 2
        detail = self.detail()
        if len(detail) > room:
            detail = detail[: max(room - 3, 0)] + "..."

        visible_len = len(percent_text) + 1 + BAR_WIDTH + 2 + len(detail)
        line = (
            paint(percent_text, "green", bold=True)
            + " "
            + paint(self.full * filled, "green")
            + paint(self.empty * (BAR_WIDTH - filled), "dim")
            + "  "
            + detail
        )
        sys.stdout.write("\r" + line + " " * max(self.last_len - visible_len, 0))
        sys.stdout.flush()
        self.last_len = visible_len


def free_zip_path(out_dir: Path, name: str) -> Path:
    path = out_dir / f"{name}.zip"
    count = 0
    while path.exists():
        count += 1
        path = out_dir / f"{name} ({count}).zip"
    return path


def open_link(url: str, password: str | None):
    for _ in range(3):
        try:
            return fetch_listing(url, password)
        except PasswordRequiredError:
            if not sys.stdin.isatty():
                raise SystemExit("Error: password required or incorrect (use -p PASSWORD).")
            status("PASSWORD REQUIRED" if password is None else "WRONG PASSWORD")
            sys.stdout.write(f"{paint('PASSWORD', 'green', bold=True)} {paint('>', 'green')} ")
            sys.stdout.flush()
            password = getpass.getpass("")
    raise SystemExit("Error: password required or incorrect.")


def parse_args(argv):
    p = argparse.ArgumentParser(
        prog="cli.py",
        description="Download a gofile.io link as a ZIP from the terminal.",
    )
    p.add_argument("url", nargs="?", help="gofile.io link, e.g. https://gofile.io/d/XXXXXX (asked for if left out)")
    p.add_argument("-p", "--password", help="password of the link (asked for if it is needed)")
    p.add_argument("-o", "--output", default=".", help="folder to save the ZIP in (default: current folder)")
    p.add_argument("-n", "--name", help="ZIP name without .zip (default: the link id)")
    p.add_argument("-s", "--sort", choices=["name", "size"],
                   help="sort the list: name = A-Z, size = biggest first")
    p.add_argument("-r", "--reverse", action="store_true", help="reverse the order chosen with --sort")
    p.add_argument("-a", "--all", action="store_true", help="download every file without asking")
    p.add_argument("-l", "--list", action="store_true", help="only show the file list, download nothing")
    p.add_argument("--compress", action="store_true",
                   help="compress the ZIP (slower; videos and images hardly get smaller)")
    p.add_argument("--no-color", action="store_true", help="turn off colours")
    return p.parse_args(argv)


def run(argv=None) -> int:
    args = parse_args(argv)
    setup_color(args.no_color)
    interactive = sys.stdin.isatty()
    out_dir = Path(args.output).expanduser()
    sort_key, reverse = args.sort, args.reverse
    compress = args.compress

    print_header()
    row("SERVICE", "gofile.io")
    row("OUTPUT", str(out_dir.resolve()))
    row("SORT", sort_description(sort_key, reverse))

    url = args.url
    if not url:
        if not interactive:
            return fail("no link given. Usage: cli.py URL")
        status("AWAITING URL")
        print()
        url = prompt("SOURCE URL")
        if not url:
            return fail("no link entered")
        print()
    else:
        row("SOURCE", url, "cyan")

    status("CONNECTING")
    session, content_id, root_name, files = open_link(url, args.password)
    if not files:
        return fail("no files were found")

    zip_name = sanitize_zip_name(args.name, content_id)
    total_size = sum(f["size"] or 0 for f in files)
    row("CONTENT", root_name, "cyan")
    row("FILES", f"{len(files)} files, {format_bytes(total_size)}")
    status("CONTENT LOADED", "green")

    while True:
        block = Block()
        shown = sort_files(files, sort_key, reverse)
        if sort_key:
            block.line(fmt_row("SORT", sort_description(sort_key, reverse)))
        print_listing(shown, block)
        if args.list:
            return 0
        if args.all or not interactive:
            selected = shown
            break
        picked = ask_selection(len(shown), block)
        if isinstance(picked, str):
            reverse = (not reverse) if sort_key == picked else False
            sort_key = picked
            block.erase()
            continue
        selected = [shown[i] for i in picked]
        break
    selected_size = sum(f["size"] or 0 for f in selected)

    def draw_summary(block: Block):
        block.line()
        block.line(fmt_row("SELECTED", f"{len(selected)} of {len(files)} files, {format_bytes(selected_size)}"))
        block.line(fmt_row("OUTPUT", str(out_dir.resolve())))
        block.line(fmt_row("ZIP", zip_path.name, "cyan"))
        block.line(fmt_row("COMPRESSION", "Deflate (smaller, slower)" if compress else "None (fast)"))
        block.line(fmt_row("STATUS", "READY", "yellow", bold=True))

    notice = ""
    while True:
        zip_path = free_zip_path(out_dir, zip_name)
        block = Block()
        draw_summary(block)
        if args.all or not interactive:
            break

        if notice:
            block.line(paint(f"  {notice}", "red"))
            notice = ""
        block.line()
        block.line(paint("Change a setting:  o = output folder   n = ZIP name   c = compression", "dim"))
        start_prompt = "Press ENTER to start download... "
        answer = block.ask(paint(start_prompt, "green", bold=True), start_prompt).lower()
        if answer == "":
            if block.erase():
                draw_summary(Block())
            break
        if answer == "o":
            new = block.ask(*prompt_parts("OUTPUT FOLDER"))
            if new:
                try:
                    Path(new).expanduser().mkdir(parents=True, exist_ok=True)
                    out_dir = Path(new).expanduser()
                except OSError:
                    notice = "That folder cannot be used."
        elif answer == "n":
            new = block.ask(*prompt_parts("ZIP NAME"))
            if new:
                zip_name = sanitize_zip_name(new, zip_name)
        elif answer == "c":
            compress = not compress
        else:
            notice = "Type o, n or c, or press ENTER to start."
        block.erase()
    print()

    out_dir.mkdir(parents=True, exist_ok=True)
    part_path = zip_path.with_name(zip_path.name + ".part")

    display = ProgressDisplay(selected)
    try:
        pack_files(
            session, selected, root_name, str(part_path),
            compress=compress,
            log=display.log, set_progress=display.set_progress, add_progress=display.add_progress,
        )
        os.replace(part_path, zip_path)
    except BaseException:
        display.abort()
        part_path.unlink(missing_ok=True)
        raise

    display.finish()
    print()
    status("DELIVERED", "green")
    row("SAVED", str(zip_path.resolve()), "cyan")
    row("SIZE", format_bytes(zip_path.stat().st_size))
    return 0


def main(argv=None) -> int:
    try:
        return run(argv)
    except KeyboardInterrupt:
        print(paint("\nCancelled.", "yellow"))
        return 130
    except (requests.ConnectTimeout, requests.ConnectionError) as e:
        print()
        print(paint(f"Error: could not reach gofile ({e.__class__.__name__}).", "red"))
        print("Check your connection. If you run this on a VPS or cloud server, gofile may block that IP address.")
        return 1
    except Exception as e:
        print()
        return fail(str(e))


if __name__ == "__main__":
    sys.exit(main())
