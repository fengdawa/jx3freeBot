from pathlib import Path

import pytest

from jx3_bot.config import ConfigError, load_config, parse_config


def test_read_example_and_hide_values(tmp_path, monkeypatch, env):
    source = Path(__file__).resolve().parents[3] / "jx3_bot/config.example.toml"
    token = env["ONEBOT_TEST_TOKEN"]
    monkeypatch.setenv("JX3_ONEBOT_TOKEN", token)
    with pytest.raises(ConfigError, match="onebot.expected_self_id"):
        load_config(source)
    path = tmp_path / "sample.toml"
    text = source.read_text(encoding="utf-8").replace("<机器人账号>", "7701")
    path.write_text(text.replace("<管理员账号>", "7702"), encoding="utf-8-sig")
    cfg = load_config(path)
    assert cfg.onebot.token == token
    assert cfg.access.group_require_at
    assert cfg.jx3["query_timeout_seconds"] == 8
    assert not cfg.jx3["enable_push"]
    for value in (token, "7701", "7702"):
        assert value not in repr((cfg, cfg.onebot, cfg.access))


def test_bad_path_and_bad_toml_do_not_reveal_input(tmp_path):
    sample = tmp_path / "private.toml"
    for path in [tmp_path, sample]:
        with pytest.raises(ConfigError, match=r"^config.path$"):
            load_config(path)
    sample.write_text("value = '[unterminated", encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        load_config(sample)
    assert str(exc.value) == "config.toml"
    assert "unterminated" not in str(exc.value)
    assert str(sample) not in str(exc.value)


def test_state_directory_must_not_be_a_file(tmp_path, monkeypatch):
    sample = tmp_path / "config.toml"
    sample.write_text("", encoding="utf-8")
    monkeypatch.setenv("JX3_DATA_DIR", str(sample / "child"))
    with pytest.raises(ConfigError, match="^JX3_DATA_DIR$"):
        load_config(sample)


@pytest.mark.parametrize(("key", "value"), [
    ("onebot.url", "http://127.0.0.1/"),
    ("onebot.url", "ws://example.org:99999/"),
    ("onebot.url", "ws://localhost:/"),
    ("onebot.url", "ws://" + "u" + ":" + "p" + "@localhost/"),
    ("onebot.url", "ws://localhost/?access_token=" + "tok"),
    ("onebot.url", "ws://localhost/api"),
    ("onebot.url", "ws://localhost/#fragment"),
    ("onebot.url", "ws://[bad/"),
    ("onebot.expected_self_id", "<机器人账号>"),
    ("onebot.expected_self_id", "0"),
    ("onebot.expected_self_id", 123),
    ("onebot.instance", "../instance"),
    ("onebot.queue_size", False),
    ("onebot.queue_size", 0),
    ("onebot.action_timeout_seconds", -1),
    ("onebot.token_env", "invalid-name"),
    ("access.admin_ids", ["-1"]),
    ("access.allowed_group_ids", "7703"),
    ("access.allowed_private_ids", [True]),
    ("access.private_enabled", 1),
    ("access.group_require_at", "false"),
    ("jx3.max_items", 21),
    ("jx3.query_timeout_seconds", True),
    ("jx3.enable_file_logging", 0),
    ("jx3.default_server", 123),
    *[("jx3.enable_" + name, True) for name in ("fun", "macro", "builds", "price_history")],
    *[("jx3.enable_" + name, "true") for name in ("events", "push", "818", "earthquake")],
])
def test_invalid_field_reports_only_its_name(settings, env, key, value):
    section, name = key.split(".")
    settings[section][name] = value
    with pytest.raises(ConfigError) as error:
        parse_config(settings, env)
    assert str(error.value) == key


def test_event_switches_are_opt_in_and_do_not_enable_each_other(settings, env):
    switches = {"enable_events", "enable_push", "enable_818", "enable_earthquake"}
    defaults = parse_config(settings, env).jx3
    assert all(defaults[key] is False for key in switches)
    settings["jx3"]["enable_events"] = True
    options = parse_config(settings, env).jx3
    assert options["enable_events"] is True
    assert all(options[key] is False for key in switches - {"enable_events"})


@pytest.mark.parametrize("token", [None, "", "x y", "x\r\nHeader: extra", "中文"])
def test_missing_or_invalid_token(settings, token):
    with pytest.raises(ConfigError, match=r"^onebot.token_env$"):
        parse_config(settings, {} if token is None else {"ONEBOT_TEST_TOKEN": token})


def test_unknown_options_do_not_silently_override_defaults(settings, env):
    settings["onebot"]["token"] = "secret"
    with pytest.raises(ConfigError, match=r"^onebot$"):
        parse_config(settings, env)


@pytest.mark.parametrize("change", [
    {"self_id": 111}, {"user_id": 7701}, {"group_id": 777},
    {"post_type": "notice"}, {"message_type": "discussion"}, {"user_id": False},
])
def test_reject_foreign_messages(settings, env, message, change):
    cfg = parse_config(settings, env)
    assert cfg.access.allows(message, cfg.onebot.expected_self_id)
    assert not cfg.access.allows(message | change, cfg.onebot.expected_self_id)


def test_access_is_closed_by_default_and_private_does_not_grant_admin(settings, env, message):
    settings["access"]["allowed_group_ids"] = []
    access = parse_config(settings, env).access
    assert not access.allows(message, "7701")
    private = {"post_type": "message", "message_type": "private",
               "self_id": "7701", "user_id": "7702"}
    tester = private | {"user_id": "7708"}
    assert access.allows(private, "7701")
    assert not access.allows(tester, "7701")
    settings["access"]["allowed_private_ids"] = ["7708"]
    access = parse_config(settings, env).access
    assert access.allows(tester, "7701")
    assert not access.allows(private, "7701")
    assert "7708" not in access.admin_ids
    settings["access"]["private_enabled"] = False
    assert not parse_config(settings, env).access.allows(tester, "7701")
