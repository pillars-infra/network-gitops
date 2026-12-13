import copy
from release_event import candidates


def test_published_release():
    sub = dict(customer="one", repository="supplier/edge", channel="stable", mode="candidate",
               tag="v1", manifest="sha256:abc")
    latest = dict(id=1, tag_name="v1", draft=False, prerelease=False,
                  assets=[dict(name="release-manifest.json", digest=sub["manifest"])])
    event = dict(action="published", repository=dict(full_name=sub["repository"]),
                 release=dict(id=1, tag_name="v1"))
    first = candidates(event, latest, [sub])
    assert len(first) == 1 and first == candidates(copy.deepcopy(event), latest, [sub])
    for patch in [dict(id=2), dict(tag_name="v2"), dict(draft=True), dict(prerelease=True),
                  dict(assets=[]), dict(assets=latest["assets"] * 2)]:
        assert not candidates(event, latest | patch, [sub])
    for patch in [dict(mode="off"), dict(repository="other"), dict(manifest="wrong"), dict(tag="v2")]:
        assert not candidates(event, latest, [sub | patch])
    assert not candidates(event | dict(action="edited"), latest, [sub])
