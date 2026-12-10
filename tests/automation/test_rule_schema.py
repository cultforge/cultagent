"""Rule schema v1: parsing, validation errors, limits, placeholders, JSON Schema."""

from __future__ import annotations

import copy

import pytest

from cultagent.automation.rules.schema import (
    RuleValidationError,
    json_schema,
    parse_duration,
    parse_rule,
)

from .conftest import STONE_AGE_PATH, stone_age


def test_stone_age_example_parses() -> None:
    rule = parse_rule(STONE_AGE_PATH.read_text(encoding="utf-8"))
    assert rule.id == "stone_age"
    assert rule.threshold == 30
    assert rule.repeat.mode == "once"
    assert rule.action_kinds() == ["give_items", "message"]
    assert not rule.uses_commands
    assert "minecraft:stone_hoe" in rule.item_ids()


def test_unknown_fields_rejected() -> None:
    doc = stone_age()
    doc["trigger"]["surprise"] = 1
    with pytest.raises(RuleValidationError) as exc:
        parse_rule(doc)
    assert any("surprise" in e["loc"] for e in exc.value.errors)


def test_bad_item_id_rejected() -> None:
    doc = stone_age()
    doc["actions"][0]["give_items"]["items"][0]["item"] = "Stone Pickaxe"
    with pytest.raises(RuleValidationError):
        parse_rule(doc)


def test_bad_rule_id_and_schema() -> None:
    doc = stone_age()
    doc["id"] = "Stone Age!"
    with pytest.raises(RuleValidationError):
        parse_rule(doc)
    doc = stone_age()
    doc["schema"] = "cultagent.automation/v9"
    with pytest.raises(RuleValidationError):
        parse_rule(doc)


def test_placeholders_validated() -> None:
    doc = stone_age()
    doc["actions"][1]["message"]["text"] = "Hi {player} from {server_secret}"
    with pytest.raises(RuleValidationError) as exc:
        parse_rule(doc)
    assert "placeholder" in str(exc.value)
    doc["actions"][1]["message"]["text"] = "Hi {player} ({player_uuid}) {count} {rule}"
    assert parse_rule(doc)


def test_condition_tree_limits() -> None:
    doc = stone_age()
    deep = {"progress": {"gte": 1}}
    for _ in range(5):
        deep = {"all": [deep]}
    doc["when"] = deep
    with pytest.raises(RuleValidationError) as exc:
        parse_rule(doc)
    assert "deeper" in str(exc.value)
    doc["when"] = {"any": [{"progress": {"gte": i}} for i in range(40)]}
    with pytest.raises(RuleValidationError) as exc:
        parse_rule(doc)
    assert "nodes" in str(exc.value)


def test_condition_node_needs_exactly_one_key() -> None:
    doc = stone_age()
    doc["when"] = {"progress": {"gte": 3}, "dimension": "minecraft:overworld"}
    with pytest.raises(RuleValidationError):
        parse_rule(doc)


def test_repeatable_requires_threshold() -> None:
    doc = stone_age()
    doc["repeat"] = {"mode": "repeatable"}
    doc["when"] = {"player": {"gamemode": "survival"}}
    with pytest.raises(RuleValidationError) as exc:
        parse_rule(doc)
    assert "repeatable" in str(exc.value)


def test_match_keys_must_fit_event() -> None:
    doc = stone_age()
    doc["trigger"]["match"] = {"entity": "minecraft:zombie"}
    with pytest.raises(RuleValidationError):
        parse_rule(doc)


def test_run_command_flags_and_cleanup() -> None:
    doc = copy.deepcopy(stone_age())
    doc["actions"].append({"run_command": {"command": "/effect give {player} speed 10"}})
    rule = parse_rule(doc)
    assert rule.uses_commands
    cmd = rule.actions[-1].spec
    assert cmd.command.startswith("effect ")
    assert cmd.root == "effect"
    doc["actions"][-1] = {"run_command": {"command": "say hi\nop Notch"}}
    with pytest.raises(RuleValidationError):
        parse_rule(doc)


def test_action_needs_exactly_one_kind() -> None:
    doc = stone_age()
    doc["actions"] = [{"message": {"text": "a"}, "add_xp": {"levels": 1}}]
    with pytest.raises(RuleValidationError):
        parse_rule(doc)


def test_durations() -> None:
    assert parse_duration("10m") == 600
    assert parse_duration("2d") == 172800
    with pytest.raises(ValueError):
        parse_duration("10 minutes")


def test_json_schema_export() -> None:
    schema = json_schema()
    assert schema["$id"] == "cultagent.automation/v1"
    assert "trigger" in schema["properties"]
    assert "schema" in schema["properties"]
