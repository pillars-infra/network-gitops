"""Only emit reviewed candidates. The delivery authority owns approvals and writes."""
import json
from pathlib import Path
import sys


def candidates(event, latest, subscriptions):
    if event.get("action") != "published":
        return []
    repo = event["repository"]["full_name"]
    release = event["release"]
    if release["id"] != latest["id"] or release["tag_name"] != latest["tag_name"]:
        return []
    if latest["draft"] or latest["prerelease"]:
        return []
    digests = [a["digest"] for a in latest["assets"] if a["name"] == "release-manifest.json"]
    return [dict(customer=s["customer"], repository=repo, release=latest["id"],
                 tag=s["tag"], manifest=s["manifest"],
                 requestID=f'{s["customer"]}/{repo}/{latest["id"]}/{s["manifest"]}')
            for s in subscriptions if s["mode"] == "candidate" and s["channel"] == "stable"
            and s["repository"] == repo and s["tag"] == latest["tag_name"]
            and digests == [s["manifest"]]]


if __name__ == "__main__":
    subscriptions = json.loads(Path(__file__).with_name("subscriptions.json").read_text())
    result = candidates(json.loads(Path(sys.argv[1]).read_text())["client_payload"],
                        json.load(sys.stdin), subscriptions)
    print(json.dumps(result, indent=2))
