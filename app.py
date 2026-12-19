#!/usr/bin/env python3
"""
godown — gofile.io downloader web app

Runs locally or on a free web service such as Render. All the work (token
calculation, content lookup, downloading and zipping) happens on the server,
and the finished ZIP is handed to the browser as a normal download.

Flow:
    1. POST /api/list          Fetch only the file list (name, size, thumbnail flag) from a URL
    2. GET  /api/thumbnail/..  Relay each thumbnail image through the server
    3. POST /api/start         Download the selected files and pack them into a ZIP
    4. GET  /api/status/..     Poll the log and the progress (percent) of the job
    5. GET  /download/..       Hand the finished ZIP to the browser

Run locally:
    pip install -r requirements.txt
    python app.py
    Then open http://127.0.0.1:5000 in a browser.
"""
from __future__ import annotations  # keeps the type hints working on Python 3.9

import hashlib
import os
import re
import tempfile
import threading
import time
import uuid
import zipfile
from pathlib import Path

import requests
from flask import Flask, Response, jsonify, render_template, request, send_file

app = Flask(__name__)

API_BASE = "https://api.gofile.io"
USER_AGENT = "Mozilla/5.0"
WT_SALT = "12af056dacea0b"  # fixed salt used by the official gofile web client

# Where finished ZIPs are kept until they are downloaded (or expire)
JOB_STORAGE_DIR = Path(tempfile.gettempdir()) / "gofile_intake_jobs"
JOB_STORAGE_DIR.mkdir(parents=True, exist_ok=True)

# How long an uncollected ZIP / file list is kept before it is cleaned up
MAX_AGE_SECONDS = 2 * 60 * 60  # 2 hours

CHUNK_SIZE = 1 << 16

# Share of the progress bar given to downloading. The rest is ZIP creation.
DOWNLOAD_WEIGHT = 85

JOBS: dict = {}
JOBS_LOCK = threading.Lock()

# File lists fetched from a URL and waiting for the user's selection.
# Each listing keeps its own gofile session and file info.
LISTINGS: dict = {}
LISTINGS_LOCK = threading.Lock()


class PasswordRequiredError(RuntimeError):
    """Raised when a password is required or the given one is wrong."""


def sanitize_zip_name(name: str | None, fallback: str) -> str:
    """Turn the user-supplied ZIP name into a safe file name. Falls back if empty or invalid."""
    name = (name or "").strip()
    if name.lower().endswith(".zip"):
        name = name[:-4]
    name = re.sub(r'[\\/:*?"<>|]', "_", name).strip().rstrip(". ")
    name = name[:150]
    return name or fallback


def safe_segment(name: str, fallback: str = "file") -> str:
    """Make a single file or folder name safe to create on disk.
    Path separators are replaced and '.' / '..' are rejected so a name can never escape its folder."""
    name = re.sub(r"[\\/\x00]", "_", str(name or ""))
    return fallback if name.strip() in ("", ".", "..") else name


def unique_path(dest_dir: str, name: str, used: set) -> str:
    """Return a path inside dest_dir that does not collide with a file saved earlier.

    A repeated name becomes 'name (1).ext', 'name (2).ext', ... Collisions are checked
    case-insensitively, because ZIP extractors on Windows and macOS treat 'A.txt' and
    'a.txt' as the same file."""
    stem, ext = os.path.splitext(name)
    candidate = name
    count = 0
    while os.path.join(dest_dir, candidate).casefold() in used:
        count += 1
        candidate = f"{stem} ({count}){ext}"
    path = os.path.join(dest_dir, candidate)
    used.add(path.casefold())
    return path


# ---------------- gofile API helper ----------------

def extract_content_id(url_or_id: str) -> str:
    if "gofile.io/d/" in url_or_id:
        return url_or_id.split("gofile.io/d/")[-1].split("?")[0].split("/")[0]
    return url_or_id.rstrip("/").split("/")[-1]


def generate_website_token(user_agent: str, account_token: str) -> str:
    """Compute X-Website-Token the same way the official gofile web client does."""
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
    """Download url to dest_path. on_chunk(n) is called with the size of each chunk written."""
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
    """Walk the gofile content tree and flatten it into a plain list of files.
    The folder structure is kept as each file's rel_dir (relative folder path)."""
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


# ---------------- progress ----------------

def new_progress(files: list) -> dict:
    return {
        "phase": "downloading",  # downloading -> zipping -> done
        "downloaded": 0,  # bytes downloaded so far
        "total": sum(int(f.get("size") or 0) for f in files),  # bytes expected, as reported by gofile
        "zipped": 0,  # bytes written into the ZIP so far
        "zip_total": 0,  # bytes to be written into the ZIP (known once downloading is over)
        "files_done": 0,
        "files_total": len(files),
        "file_index": 0,  # 1-based index of the file being downloaded
    }


def progress_percent(p: dict) -> int:
    """Overall percent (0-100): downloading fills the first DOWNLOAD_WEIGHT %, ZIP creation the rest.
    It stays below 100 until the job is really done."""
    if p["phase"] == "done":
        return 100

    if p["phase"] == "zipping":
        fraction = p["zipped"] / p["zip_total"] if p["zip_total"] else 1.0
        return min(99, DOWNLOAD_WEIGHT + int((100 - DOWNLOAD_WEIGHT) * min(fraction, 1.0)))

    if p["total"] > 0:
        fraction = p["downloaded"] / p["total"]
    else:  # gofile reported no sizes, so count files instead
        fraction = p["files_done"] / max(p["files_total"], 1)
    return min(DOWNLOAD_WEIGHT, int(DOWNLOAD_WEIGHT * min(fraction, 1.0)))


def add_file_to_zip(zf: zipfile.ZipFile, path: str, arcname: str, on_chunk):
    """Write one file into the ZIP in chunks so that progress can be reported."""
    info = zipfile.ZipInfo.from_file(path, arcname)
    info.compress_type = zipfile.ZIP_DEFLATED
    with open(path, "rb") as src, zf.open(info, "w") as dst:
        while True:
            chunk = src.read(CHUNK_SIZE)
            if not chunk:
                break
            dst.write(chunk)
            on_chunk(len(chunk))


# ---------------- job runner (downloads the selected files) ----------------

def run_job(job_id: str, session: requests.Session, files: list, root_name: str, zip_name: str):
    def log(msg: str):
        with JOBS_LOCK:
            JOBS[job_id]["log"].append(msg)

    def set_progress(**fields):
        with JOBS_LOCK:
            JOBS[job_id]["progress"].update(fields)

    def add_progress(field: str, amount: int):
        with JOBS_LOCK:
            JOBS[job_id]["progress"][field] += amount

    # The stored name is the job_id to avoid collisions; the name the user sees is zip_name
    zip_path = str(JOB_STORAGE_DIR / f"{job_id}.zip")

    try:
        with tempfile.TemporaryDirectory() as tmp_root:
            target_dir = os.path.join(tmp_root, safe_segment(root_name, "download"))
            os.makedirs(target_dir, exist_ok=True)

            used: set = set()  # paths already taken, used to number duplicate names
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
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for path in saved:
                    add_file_to_zip(
                        zf, path, os.path.relpath(path, target_dir), lambda n: add_progress("zipped", n)
                    )

        with JOBS_LOCK:
            job = JOBS[job_id]
            job["status"] = "done"
            job["zip_path"] = zip_path
            job["download_name"] = f"{zip_name}.zip"
            job["created_at"] = time.time()
            job["progress"]["phase"] = "done"
            job["log"].append("Done. Ready to download.")

    except Exception as e:  # noqa: BLE001
        try:
            os.remove(zip_path)  # do not leave a half-written ZIP behind
        except OSError:
            pass
        with JOBS_LOCK:
            JOBS[job_id]["status"] = "error"
        log(f"Error: {e}")


def cleanup_old_entries():
    """Remove ZIPs and file lists that nobody collected (keeps disk and memory in check)."""
    while True:
        time.sleep(600)
        cutoff = time.time() - MAX_AGE_SECONDS

        with JOBS_LOCK:
            expired_jobs = [
                jid
                for jid, j in JOBS.items()
                if j["status"] != "running" and j.get("created_at", 0) and j["created_at"] < cutoff
            ]
            for jid in expired_jobs:
                zip_path = JOBS[jid].get("zip_path")
                if zip_path and os.path.isfile(zip_path):
                    try:
                        os.remove(zip_path)
                    except OSError:
                        pass
                del JOBS[jid]

        with LISTINGS_LOCK:
            expired_listings = [lid for lid, l in LISTINGS.items() if l["created_at"] < cutoff]
            for lid in expired_listings:
                del LISTINGS[lid]


threading.Thread(target=cleanup_old_entries, daemon=True).start()


# ---------------- routes ----------------

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/ping")
def ping():
    """Lightweight endpoint for periodic pings from an uptime monitor (UptimeRobot, cron-job.org, ...)
    so that Render's free plan does not put the app to sleep."""
    return "ok", 200


@app.route("/api/list", methods=["POST"])
def list_contents():
    data = request.get_json(force=True) or {}
    url = (data.get("url") or "").strip()
    password = data.get("password") or None

    if not url:
        return jsonify({"error": "No URL was provided"}), 400

    try:
        content_id = extract_content_id(url)
        password_hash = hashlib.sha256(password.encode()).hexdigest() if password else None

        session = make_session()
        account_token = get_guest_token(session)
        content = get_content(session, content_id, account_token, password_hash)
        root_name, files = build_file_list(session, content, account_token, password_hash)
    except PasswordRequiredError:
        return jsonify({"error": "Password required or incorrect."}), 400
    except Exception as e:  # noqa: BLE001
        return jsonify({"error": f"Error: {e}"}), 400

    if not files:
        return jsonify({"error": "No files were found"}), 400

    listing_id = uuid.uuid4().hex
    with LISTINGS_LOCK:
        LISTINGS[listing_id] = {
            "session": session,
            "root_name": root_name,
            "content_id": content_id,
            "files": {f["id"]: f for f in files},
            "created_at": time.time(),
        }

    return jsonify(
        {
            "listing_id": listing_id,
            "root_name": root_name,
            "content_id": content_id,
            "files": [
                {
                    "id": f["id"],
                    "name": f["name"],
                    "size": f["size"],
                    "mimetype": f["mimetype"],
                    "has_thumbnail": bool(f.get("thumbnail")),
                    "rel_dir": f["rel_dir"],
                }
                for f in files
            ],
        }
    )


@app.route("/api/thumbnail/<listing_id>/<file_id>")
def thumbnail(listing_id, file_id):
    listing = LISTINGS.get(listing_id)
    if not listing:
        return "", 404
    file_info = listing["files"].get(file_id)
    if not file_info or not file_info.get("thumbnail"):
        return "", 404
    try:
        r = listing["session"].get(file_info["thumbnail"], timeout=15)
        r.raise_for_status()
    except requests.RequestException:
        return "", 404
    return Response(r.content, mimetype=r.headers.get("Content-Type", "image/jpeg"))


@app.route("/api/start", methods=["POST"])
def start():
    data = request.get_json(force=True) or {}
    listing_id = data.get("listing_id")
    selected_ids = data.get("selected_ids") or []

    listing = LISTINGS.get(listing_id)
    if not listing:
        return jsonify({"error": "This file list has expired. Please enter the URL again."}), 400

    selected_files = [listing["files"][fid] for fid in selected_ids if fid in listing["files"]]
    if not selected_files:
        return jsonify({"error": "Select at least one file"}), 400

    zip_name = sanitize_zip_name(data.get("zip_name"), listing["content_id"])

    job_id = uuid.uuid4().hex
    with JOBS_LOCK:
        JOBS[job_id] = {
            "status": "running",
            "log": [],
            "zip_path": None,
            "download_name": None,
            "created_at": time.time(),
            "progress": new_progress(selected_files),
        }

    thread = threading.Thread(
        target=run_job,
        args=(job_id, listing["session"], selected_files, listing["root_name"], zip_name),
        daemon=True,
    )
    thread.start()

    return jsonify({"job_id": job_id})


@app.route("/api/status/<job_id>")
def status(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return jsonify({"error": "not found"}), 404
        p = job["progress"]
        # zip_path is an internal path, so it is never sent to the client
        payload = {
            "status": job["status"],
            "log": list(job["log"]),
            "ready": job["status"] == "done",
            "progress": {
                "phase": p["phase"],
                "percent": progress_percent(p),
                "file_index": p["file_index"],
                "files_total": p["files_total"],
            },
        }
    return jsonify(payload)


@app.route("/download/<job_id>")
def download(job_id):
    job = JOBS.get(job_id)
    if not job or job["status"] != "done" or not job.get("zip_path"):
        return jsonify({"error": "File not found"}), 404
    return send_file(job["zip_path"], as_attachment=True, download_name=job["download_name"])


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
