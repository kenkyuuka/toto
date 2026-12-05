"""CLI extract/insert tests for Seraph engine ``.scn`` scripts."""

import pytest
from click.testing import CliRunner

from toto.toto import cli

from .test_seraph_scn import NARRATION, QUOTE, pages, sample, zen


@pytest.mark.integration
def test_extract_translate_insert(tmp_path):
    """A whole unpacked archive goes through, data tables included, with the default width."""
    src, workpath, transdir, outpath = (tmp_path / d for d in ("src", "working", "trans", "output"))
    src.mkdir()
    table = bytes.fromhex("06ca031400000000000000")
    (src / "00000.scn").write_bytes(table)
    (src / "00006.scn").write_bytes(sample())
    (src / "_seraph_manifest.json").write_text("{}")

    common = ["--workpath", str(workpath), "--filetype", "seraph"]
    runner = CliRunner()
    result = runner.invoke(cli, ["extract", str(src), "--outpath", str(transdir), *common])
    assert result.exit_code == 0, result.output

    (trans_file,) = transdir.rglob("*.trans*.txt")
    assert trans_file.read_text(encoding="utf_8").splitlines() == [NARRATION, QUOTE]
    text = "Alice was beginning to get very tired of sitting by her sister."
    trans_file.write_text(f"{text}\n{QUOTE}\n", encoding="utf_8")

    result = runner.invoke(cli, ["insert", str(transdir), "--outpath", str(outpath), *common])
    assert result.exit_code == 0, result.output

    assert (outpath / "00000.scn").read_bytes() == table
    assert pages((outpath / "00006.scn").read_bytes()) == [
        [zen("Alice was beginning to get very tired of"), zen("sitting by her sister.")],
        ["「たいへんだ、", "　遅刻してしまう！」"],
    ]
