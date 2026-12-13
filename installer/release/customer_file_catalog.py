"""Publish or promote one installation in a private, customer-owned POSIX store."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile

from stage_customer_upgrade import digest, mount_revision, prepare, promote, publish, require, stage


def private_dir(path):
    require(not path.is_symlink() and path.is_dir() and path.stat().st_uid == os.getuid()
            and not path.stat().st_mode & 0o077, "expected private owner directory")


def read(path):
    require(not path.is_symlink() and path.is_file(), "expected regular catalog file")
    return path.read_bytes()


def update(store, installation, expected, receipt, manifest, revision=None, transition=prepare):
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", installation), "invalid installation")
    private_dir(store)
    head = store / "current"
    with (store / ".catalog.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        require(head.is_symlink() and re.fullmatch(r"pending-[a-z0-9_]+", os.readlink(head)),
                "invalid current pointer")
        base = store / os.readlink(head)
        private_dir(base)
        cfg = json.loads(read(base / (installation + ".json")))
        customer = cfg["customer"]
        recipe = read(base / "recipe.json")
        require(digest(recipe) == expected == customer["recipeSha256"], "stale baseline")
        for key, name in (("recipeFile", "recipe.json"), ("baselineRecipeFile", "baseline-recipe.json"),
                          ("catalogFile", "catalog.json")):
            require(Path(customer[key]).name == name, "unexpected active filename")
        inputs = cfg, json.loads(recipe), read(base / "catalog.json"), receipt, manifest
        if revision is None:
            phase, files = stage(*inputs, transition)
        else:
            phase, files = promote(*inputs, revision, transition)
        candidate = mount_revision(files, installation)
        sha = digest(files["recipe.json"])[7:]
        parent = base
        for part in ("revisions", installation):
            parent /= part
            if revision is None:
                parent.mkdir(mode=0o700, exist_ok=True)
            private_dir(parent)
        dest = parent / sha
        if revision is None and not os.path.lexists(dest):
            pending = parent / publish(parent, candidate)
            pending.rename(dest)
        private_dir(dest)
        require({p.name for p in dest.iterdir()} == set(candidate) and
                all(read(dest / k) == v for k, v in candidate.items()), "candidate changed")
        if revision is not None:
            files[installation + ".json"] = files.pop("config.json")
            successor = publish(store, files)
            # Keep the previous generation intact for existing readers.
            with tempfile.TemporaryDirectory(dir=store) as tmp:
                link = Path(tmp) / "next"
                link.symlink_to(successor)
                require(os.readlink(head) == base.name, "head changed")
                os.replace(link, head)
        return dict(phase=phase, recipeRevision=sha, promoted=revision is not None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("store", "receipt", "manifest"):
        parser.add_argument("--" + field, type=Path, required=True)
    parser.add_argument("--installation", required=True)
    parser.add_argument("--expected", required=True)
    parser.add_argument("--promote-revision")
    parser.add_argument("--atlantic-session", action="store_true")
    args = parser.parse_args()
    transition = prepare
    if args.atlantic_session:
        from atlantic_session_repair import prepare_session
        transition = prepare_session
    print(json.dumps(update(args.store, args.installation, args.expected,
                            json.loads(read(args.receipt)), read(args.manifest),
                            args.promote_revision, transition)))
