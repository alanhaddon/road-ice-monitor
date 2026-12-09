#!/usr/bin/env python3
"""
Automatic calibration loop between the Pi and Claude, through GitHub.

    python3 calibrate.py upload [--note "console shows 31 68 29.85"]
        Take a photo, read it, try --align, and push everything (photo, boxes
        drawn on it, readings, align result, config.json) to the `calibration`
        branch, then post a comment on the calibration inbox pull request.
        That comment wakes Claude, who fixes config.json and pushes it to main.
        Typing what the console shows in --note helps a lot.

    python3 calibrate.py check
        Run by the ice-calibrate timer every 10 minutes. If main has new commits,
        pull them. Then, if something changed or the monitor flagged failed
        readings (data/needs_calibration), read the console:
          all three numbers fine   -> done
          otherwise try --align    -> save it if all three then read fine
          still wrong              -> upload (at most 3 times a day)

    python3 calibrate.py status
        Show what the loop has been doing (data/calibration.log).

Needs a GitHub token in ~/.config/road-ice-monitor/token (see README).
"""
import argparse, base64, json, os, subprocess, sys, tempfile, time, urllib.request
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
LOGF = os.path.join(DATA, "calibration.log")
FLAG = os.path.join(DATA, "needs_calibration")
STATE = os.path.join(DATA, "calibration_state.json")
SNAP = os.path.join(DATA, "calib_snapshot.jpg")   # own photo: the monitor overwrites data/snapshot.jpg
TOKEN_FILE = os.path.expanduser("~/.config/road-ice-monitor/token")
MAX_AUTO_UPLOADS_PER_DAY = 3

sys.path.insert(0, HERE)
import console_reader as C  # noqa: E402


def log(*a):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  " + " ".join(str(x) for x in a)
    print(line, flush=True)
    os.makedirs(DATA, exist_ok=True)
    with open(LOGF, "a") as f:
        f.write(line + "\n")


def git(*args, env=None, check=True, auth=False):
    cmd = ["git"]
    if auth:
        tok = token()
        hdr = base64.b64encode(f"x-access-token:{tok}".encode()).decode()
        cmd += ["-c", f"http.https://github.com/.extraheader=AUTHORIZATION: basic {hdr}"]
    r = subprocess.run(cmd + list(args), cwd=HERE, capture_output=True, text=True,
                       env={**os.environ, **(env or {})}, timeout=180)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {r.stderr.strip()[-400:]}")
    return r.stdout.strip()


def token():
    try:
        return open(TOKEN_FILE).read().strip()
    except OSError:
        sys.exit(f"No GitHub token: put one in {TOKEN_FILE} (see README, 'Automatic calibration').")


def settings():
    cfg = C.load_config()
    c = cfg.get("calibration", {})
    return cfg, c.get("repo", "alanhaddon/road-ice-monitor"), c.get("branch", "calibration"), c.get("inbox_pr")


def state():
    try:
        return json.load(open(STATE))
    except Exception:
        return {"uploads": []}


def save_state(s):
    with open(STATE, "w") as f:
        json.dump(s, f, indent=1)


def tail(path, n):
    try:
        with open(path) as f:
            return f.readlines()[-n:]
    except OSError:
        return []


def all_good(r):
    return all(r.get(k) is not None for k in ("air_temp_f", "humidity_pct", "pressure_inhg"))


def summary(r):
    return ", ".join(f"{k}={'FAILED' if r.get(k) is None else round(r[k], 2)}"
                     for k in ("air_temp_f", "humidity_pct", "pressure_inhg")) + f"  raw={r.get('raw')}"


# ------------------------------------------------------------------ upload ---
def upload(note="", reason="manual"):
    cfg, repo, branch, pr = settings()
    log("upload:", reason)
    reading = C.read_console(cfg, debug=True, image=SNAP)       # new photo + read
    C.draw_boxes(cfg, image=SNAP)
    try:
        new = C.align(cfg, image=SNAP)                         # what align would do (not saved)
        trial = json.loads(json.dumps(cfg))
        for n, b in new.items():
            trial["readings"][n]["digit_boxes"] = b
        aligned = C.read_console(trial, photo=False, image=SNAP)
    except Exception as e:
        new, aligned = {}, {"error": str(e)}
    report = {
        "time": datetime.now().isoformat(timespec="seconds"),
        "reason": reason,
        "note_from_user": note,
        "pi_commit": git("rev-parse", "--short", "HEAD", check=False),
        "reading_with_current_boxes": reading,
        "align_suggested_boxes": new,
        "reading_with_align_boxes": aligned,
        "monitor_flag": open(FLAG).read() if os.path.exists(FLAG) else "",
        "recent_forecasts": tail(os.path.join(DATA, "forecasts.csv"), 15),
    }
    files = {
        "calibration/latest/snapshot.jpg": SNAP,
        "calibration/latest/boxes.jpg": os.path.join(DATA, "boxes.jpg"),
        "calibration/latest/config.json": os.path.join(HERE, "config.json"),
    }
    for n in cfg["readings"]:
        p = os.path.join(DATA, f"debug_{n}.png")
        if os.path.exists(p):
            files[f"calibration/latest/debug_{n}.png"] = p
    rpt = os.path.join(DATA, "calibration_report.json")
    with open(rpt, "w") as f:
        json.dump(report, f, indent=2, default=str)
    files["calibration/latest/report.json"] = rpt

    # Build a commit on the calibration branch without touching the working copy.
    git("fetch", "-q", f"https://github.com/{repo}.git", f"+refs/heads/{branch}:refs/remotes/calib/{branch}", auth=True)
    parent = git("rev-parse", f"refs/remotes/calib/{branch}")
    with tempfile.TemporaryDirectory() as td:
        env = {"GIT_INDEX_FILE": os.path.join(td, "index")}
        git("read-tree", parent, env=env)
        for path, src in files.items():
            blob = git("hash-object", "-w", src)
            git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
        tree = git("write-tree", env=env)
    msg = f"Calibration upload from the Pi ({reason})"
    who = {"GIT_AUTHOR_NAME": "PotatoPi", "GIT_AUTHOR_EMAIL": "pi@localhost",
           "GIT_COMMITTER_NAME": "PotatoPi", "GIT_COMMITTER_EMAIL": "pi@localhost"}
    sha = git("commit-tree", tree, "-p", parent, "-m", msg, env=who)
    git("push", "-q", f"https://github.com/{repo}.git", f"{sha}:refs/heads/{branch}", auth=True)
    log("pushed", sha[:7], "to", branch)

    if pr:
        body = (f"Calibration upload `{sha[:7]}` ({reason}).\n\n"
                f"- Current boxes read: {summary(reading)}\n"
                f"- Align boxes read: {summary(aligned) if 'error' not in aligned else aligned['error']}\n"
                + (f"- Console shows (typed on the Pi): {note}\n" if note else "")
                + "\nFiles: `calibration/latest/` on the `calibration` branch.")
        req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/issues/{pr}/comments",
            data=json.dumps({"body": body}).encode(), method="POST",
            headers={"Authorization": f"Bearer {token()}", "Accept": "application/vnd.github+json",
                     "User-Agent": "road-ice-monitor-pi"})
        try:
            urllib.request.urlopen(req, timeout=60).read()
            log("posted comment on PR", pr)
        except Exception as e:
            log(f"photo uploaded, but the comment on PR {pr} failed ({e}). The token needs "
                "'Pull requests: Read and write' (and 'Issues: Read and write'). Tell Claude in the chat instead.")
    s = state(); s["uploads"].append(time.time()); s["last_upload_sha"] = sha; save_state(s)
    print("\nUploaded. Claude will fix the boxes and push to main; the timer pulls the fix within 10 minutes.")


# ------------------------------------------------------------------- check ---
def pull():
    """Fast-forward to origin/main. Returns True if new commits came in."""
    git("fetch", "-q", "origin", "main")
    if git("rev-parse", "HEAD") == git("rev-parse", "origin/main"):
        return False
    changed = git("diff", "--name-only", "HEAD", "origin/main").split()
    if "config.json" in changed and git("status", "--porcelain", "config.json"):
        # The new config.json from Claude replaces the local one (kept as a backup).
        os.makedirs(DATA, exist_ok=True)
        os.replace(os.path.join(HERE, "config.json"), os.path.join(DATA, "config.before-pull.json"))
        git("checkout", "--", "config.json")
        log("local config.json saved as data/config.before-pull.json")
    r = subprocess.run(["git", "merge", "--ff-only", "-q", "origin/main"], cwd=HERE, capture_output=True, text=True)
    if r.returncode != 0:
        log("can't fast-forward to origin/main (local commits?):", r.stderr.strip()[-300:])
        return False
    log("pulled", git("rev-parse", "--short", "HEAD"), "-", git("log", "-1", "--format=%s"))
    return True


def check():
    pulled = False
    try:
        pulled = pull()
    except Exception as e:
        log("pull failed:", e)
    flagged = os.path.exists(FLAG)
    if not (pulled or flagged):
        return
    cfg = C.load_config()
    try:
        r = C.read_console(cfg, image=SNAP)
    except Exception as e:                         # e.g. camera busy with the monitor's photo
        log("camera/read error, will retry next time:", e)
        return
    log("check after", "pull" if pulled else "failed readings", "->", summary(r))
    if all_good(r):
        if flagged:
            os.remove(FLAG)
        return
    new = C.align(cfg, image=SNAP)
    trial = json.loads(json.dumps(cfg))
    for n, b in new.items():
        trial["readings"][n]["digit_boxes"] = b
    a = C.read_console(trial, photo=False, image=SNAP)
    log("align ->", summary(a))
    if all_good(a):
        path = os.path.join(HERE, "config.json")
        with open(path) as f, open(path + ".bak", "w") as g:
            g.write(f.read())
        with open(path, "w") as f:                 # the monitor notices and reloads it
            json.dump(trial, f, indent=2)
        log("saved align boxes (old config kept as config.json.bak)")
        if flagged:
            os.remove(FLAG)
        return
    s = state()
    recent = [t for t in s["uploads"] if time.time() - t < 86400]
    if len(recent) >= MAX_AUTO_UPLOADS_PER_DAY:
        log(f"still wrong, but already uploaded {len(recent)} times today; waiting")
        return
    try:
        upload(reason="readings still wrong after " + ("pull" if pulled else "3 failed readings"))
        if flagged:
            os.remove(FLAG)
    except Exception as e:
        log("upload failed:", e)


def main():
    ap = argparse.ArgumentParser(description="Calibration loop: Pi <-> GitHub <-> Claude")
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("upload", help="send photo + readings to Claude for new boxes")
    u.add_argument("--note", default="", help='what the console shows, e.g. "31 68 29.85"')
    sub.add_parser("check", help="run by the timer: pull fixes, re-check, align, upload if needed")
    sub.add_parser("status", help="show the calibration log")
    a = ap.parse_args()
    if a.cmd == "upload":
        upload(a.note)
    elif a.cmd == "check":
        check()
    else:
        print(open(LOGF).read()[-4000:] if os.path.exists(LOGF) else "No calibration log yet.")


if __name__ == "__main__":
    main()
