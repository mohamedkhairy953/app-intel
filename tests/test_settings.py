from pathlib import Path

from app_intel.settings import load_settings

PROJECT = Path("D:/work/app-intel")


def test_defaults_point_at_the_local_pilot_setup():
    settings = load_settings(env={}, project_dir=PROJECT)

    assert settings.database_url == "postgresql://postgres@localhost:5432/app_intel"
    assert settings.app_list == PROJECT / "apps.txt"
    assert settings.apks_dir == PROJECT / "data" / "apks"
    assert settings.incoming_dir == PROJECT / "data" / "incoming"
    assert settings.apkeep == "apkeep"
    assert settings.source == "google-play"
    assert settings.delay == 10


def test_analyze_defaults():
    settings = load_settings(env={}, project_dir=PROJECT)

    assert settings.jadx == "jadx"
    assert settings.jadx_threads == 8
    assert settings.rg == "rg"
    assert settings.sources_dir == PROJECT / "data" / "sources"
    assert settings.work_dir == PROJECT / "data" / "work"


def test_analyze_settings_can_be_overridden():
    settings = load_settings(
        env={
            "APP_INTEL_JADX": "C:/tools/jadx/bin/jadx.bat",
            "APP_INTEL_JADX_THREADS": "12",
            "APP_INTEL_RG": "C:/tools/rg.exe",
        },
        project_dir=PROJECT,
    )

    assert settings.jadx == "C:/tools/jadx/bin/jadx.bat"
    assert settings.jadx_threads == 12
    assert settings.rg == "C:/tools/rg.exe"


def test_the_credentials_file_defaults_to_the_private_folder_outside_the_project():
    settings = load_settings(
        env={"LOCALAPPDATA": "C:/Users/someone/AppData/Local"}, project_dir=PROJECT
    )

    assert settings.apkeep_ini == Path(
        "C:/Users/someone/AppData/Local/app-intel/secrets/apkeep.ini"
    )


def test_environment_variables_override_the_defaults():
    settings = load_settings(
        env={
            "APP_INTEL_DB": "postgresql://postgres@localhost:5432/other",
            "APP_INTEL_DATA": "E:/pilot-data",
            "APP_INTEL_APPS": "E:/lists/chat-apps.txt",
            "APP_INTEL_APKEEP": "C:/tools/apkeep.exe",
            "APP_INTEL_APKEEP_INI": "C:/keys/play.ini",
            "APP_INTEL_SOURCE": "apk-pure",
            "APP_INTEL_DELAY": "2.5",
        },
        project_dir=PROJECT,
    )

    assert settings.database_url == "postgresql://postgres@localhost:5432/other"
    assert settings.apks_dir == Path("E:/pilot-data/apks")
    assert settings.app_list == Path("E:/lists/chat-apps.txt")
    assert settings.apkeep == "C:/tools/apkeep.exe"
    assert settings.apkeep_ini == Path("C:/keys/play.ini")
    assert settings.source == "apk-pure"
    assert settings.delay == 2.5


def test_provider_defaults_to_gemini_without_a_groq_key(tmp_path):
    settings = load_settings(env={"LOCALAPPDATA": str(tmp_path)}, project_dir=tmp_path)
    assert settings.provider == "gemini"
    assert settings.ask_model == "gemini-3.5-flash-lite"


def test_provider_switches_to_groq_when_a_groq_key_file_exists(tmp_path):
    secrets = tmp_path / "app-intel" / "secrets"
    secrets.mkdir(parents=True)
    (secrets / "groq.key").write_text("gsk_test\n", encoding="utf-8")

    settings = load_settings(env={"LOCALAPPDATA": str(tmp_path)}, project_dir=tmp_path)

    assert settings.provider == "groq"
    assert settings.resolve_api_key() == "gsk_test"
    assert settings.ask_model == "openai/gpt-oss-120b"
    assert settings.escalate_model == "openai/gpt-oss-120b"


def test_explicit_provider_and_models_win(tmp_path):
    env = {
        "LOCALAPPDATA": str(tmp_path),
        "APP_INTEL_PROVIDER": "groq",
        "GROQ_API_KEY": "gsk_env",
        "APP_INTEL_ASK_MODEL": "openai/gpt-oss-20b",
    }
    settings = load_settings(env=env, project_dir=tmp_path)

    assert settings.provider == "groq"
    assert settings.resolve_api_key() == "gsk_env"
    assert settings.ask_model == "openai/gpt-oss-20b"
    assert settings.escalate_model == "openai/gpt-oss-120b"


def test_gemini_provider_resolves_the_gemini_key(tmp_path):
    env = {"LOCALAPPDATA": str(tmp_path), "APP_INTEL_PROVIDER": "gemini", "GEMINI_API_KEY": "g-key"}
    settings = load_settings(env=env, project_dir=tmp_path)
    assert settings.resolve_api_key() == "g-key"


def test_gemini_wins_when_both_key_files_exist(tmp_path):
    secrets = tmp_path / "app-intel" / "secrets"
    secrets.mkdir(parents=True)
    (secrets / "gemini.key").write_text("g-key")
    (secrets / "groq.key").write_text("q-key")
    settings = load_settings(env={"LOCALAPPDATA": str(tmp_path)}, project_dir=tmp_path)
    assert settings.provider == "gemini"
