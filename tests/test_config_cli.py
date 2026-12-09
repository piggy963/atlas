import json

import pytest
from pydantic import ValidationError

from atlas.cli import main
from atlas.config import Registry, load_vocabulary


def test_registry_rejects_unknown_organization(registry):
    data = registry.model_dump()
    data["sources"][0]["organization_id"] = "unknown"
    with pytest.raises(ValidationError):
        Registry.model_validate(data)


def test_registry_rejects_cycles(registry):
    data = registry.model_dump()
    data["organizations"][0]["parent_id"] = "cambridge-genetics"
    with pytest.raises(ValidationError):
        Registry.model_validate(data)


def test_cli_init_and_report(tmp_path, capsys):
    db = tmp_path / "atlas.sqlite"
    assert main(["--db", str(db), "init"]) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["sources"] == 2
    assert main(["--db", str(db), "report"]) == 0
    assert json.loads(capsys.readouterr().out)["integrity"] == "ok"


def test_cli_requires_capture_timestamp(tmp_path, fixtures):
    with pytest.raises(SystemExit) as error:
        main(
            [
                "--db",
                str(tmp_path / "db.sqlite"),
                "discover",
                "labs",
                "--source",
                "cambridge-genetics-labs",
                "--html",
                str(fixtures / "labs.html"),
            ]
        )
    assert error.value.code == 2


def test_starter_vocabulary_has_separate_facets():
    from pathlib import Path

    vocabulary = load_vocabulary(Path("config/vocabulary.toml"))
    assert {term.facet for term in vocabulary.terms} == {
        "experimental_method",
        "computational_method",
        "topic",
    }
