from pathlib import Path
import runpy
import subprocess

import pytest

profile = runpy.run_path(str(Path(__file__).resolve().parents[1] /
                             "customers/packet-observation/re8ch_live.py"))


def test_reject_unlocked_chart(tmp_path):
    chart = tmp_path / "chart.tgz"
    chart.write_bytes(b"unknown")
    with pytest.raises(ValueError, match="rc.19"):
        profile["render"](chart, ["worker"])


def test_packet_cap_preserves_loss_notices():
    program = profile["FILTER"].replace("systime()", "100")
    data = "monitor ready\n" + "{}\n" * 9 + "CPU 2: Lost 13 events\n"
    result = subprocess.run(["awk", program], input=data, text=True, capture_output=True, check=True)
    assert result.stdout == "{}\n" * 5 + "CPU 2: Lost 13 events\n"
