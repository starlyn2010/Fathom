from core.config import AgentLimits, LLMSettings, PolicySettings, Settings
from core.hardware import profile


def test_four_gb_machine_stays_on_the_floor():
    hardware = profile.build_profile(total_ram_gb=4.0, logical_cores=4)
    data = hardware["profile"]

    assert hardware["tier"] == "micro"
    assert data["context_window"] == 1024
    assert data["memory_units"] == 150
    assert data["subagents"] is False
    assert hardware["recommended_model"]["id"] == "qwen2.5-coder-0.5b"
    assert profile.subagents_enabled(hardware) is False


def test_tier_boundaries_scale_context_and_rag():
    cases = {
        6.0: ("lite", 2048, 400),
        16.0: ("balanced", 4096, 900),
        24.0: ("power", 8192, 1800),
        64.0: ("workstation", 16384, 3500),
    }
    for ram, (tier, context, units) in cases.items():
        hardware = profile.build_profile(total_ram_gb=ram, logical_cores=8)
        assert hardware["tier"] == tier
        assert hardware["profile"]["context_window"] == context
        assert hardware["profile"]["memory_units"] == units

    assert profile.subagents_enabled(profile.build_profile(16.0, 8)) is True
    assert profile.subagents_enabled(profile.build_profile(16.0, 8), "off") is False
    assert profile.subagents_enabled(profile.build_profile(4.0, 4), "on") is True


def test_explicit_tier_override_wins():
    hardware = profile.build_profile(total_ram_gb=64.0, logical_cores=8, forced_tier="micro")
    assert hardware["tier"] == "micro"
    assert hardware["profile"]["context_window"] == 1024


def test_gpu_offloads_layers():
    hardware = profile.build_profile(total_ram_gb=16.0, logical_cores=8, gpu_vram_gb=6.0)
    assert hardware["profile"]["n_gpu_layers"] == -1
    assert hardware["profile"]["n_batch"] >= 128


def test_apply_to_settings_keeps_model_path_and_base():
    settings = Settings(
        base_path="C:/proyecto",
        llm=LLMSettings(model_path="models/qwen.gguf", n_threads=2),
        limits=AgentLimits(max_steps=6),
        policy=PolicySettings(),
    )
    hardware = profile.build_profile(total_ram_gb=4.0, logical_cores=4)
    tuned = profile.apply_to_settings(settings, hardware)

    assert tuned.llm.model_path == "models/qwen.gguf"
    assert tuned.llm.context_window == 1024
    assert tuned.limits.max_steps == 5
    assert tuned.memory_max_units == 150
    assert tuned.base_path == "C:/proyecto"


def test_slow_two_core_laptop_does_not_get_a_7b_model():
    hardware = profile.build_profile(
        total_ram_gb=15.9,
        logical_cores=4,
        physical_cores=2,
        cpu_name="Intel(R) Core(TM) i5-7300U CPU @ 2.60GHz",
        cpu_mhz=2712,
        avx2=True,
    )
    by_id = {item["id"]: item for item in hardware["catalog"]}

    assert hardware["tier"] == "balanced"
    assert hardware["cpu_class"] == "media"
    assert hardware["recommended_model"]["id"] == "qwen2.5-coder-3b"
    assert by_id["qwen2.5-coder-7b"]["fit"] == "lento"
    assert by_id["qwen3-8b"]["fit"] == "no_recomendado"
    assert by_id["qwen3-8b"]["est_tps"] < 3.0
    assert by_id["qwen3-4b"]["est_tps"] < 5.0
    assert by_id["qwen2.5-coder-3b"]["est_tps"] >= 5.0
    assert by_id["qwen2.5-coder-1.5b"]["est_tps"] >= 10.0


def test_eight_gb_machine_has_no_room_for_8b():
    hardware = profile.build_profile(
        total_ram_gb=7.5, logical_cores=4, cpu_mhz=2712, avx2=True
    )
    by_id = {item["id"]: item for item in hardware["catalog"]}

    assert hardware["tier"] == "lite"
    assert by_id["qwen3-8b"]["fit"] == "no_cabe"
    assert by_id["qwen3-4b"]["fit"] != "no_cabe"


def test_fast_desktop_still_gets_the_bigger_model():
    hardware = profile.build_profile(
        total_ram_gb=16.0, logical_cores=8, cpu_mhz=3600, avx2=True
    )
    assert hardware["recommended_model"]["id"] == "qwen2.5-coder-7b"


def test_rag_limits_scale_with_tier():
    micro = profile.build_profile(total_ram_gb=4.0, logical_cores=4)
    plus = profile.build_profile(total_ram_gb=24.0, logical_cores=8)
    workstation = profile.build_profile(total_ram_gb=64.0, logical_cores=16)

    micro_limits = profile.rag_limits(micro)
    assert micro_limits["max_file_mb"] == 2
    assert micro_limits["max_file_bytes"] == 2 * 1024 * 1024
    assert micro_limits["max_chunks"] == 120

    plus_limits = profile.rag_limits(plus)
    assert plus_limits["max_file_bytes"] > micro_limits["max_file_bytes"]
    assert plus_limits["max_chunks"] > micro_limits["max_chunks"]

    assert profile.rag_limits(workstation)["max_file_mb"] == 32


def test_user_can_override_the_rag_file_limit_within_bounds():
    hardware = profile.build_profile(total_ram_gb=16.0, logical_cores=8)

    auto = profile.resolve_rag_file_limit(hardware)
    assert auto["auto"] is True
    assert auto["max_file_mb"] == 8
    assert auto["auto_max_file_mb"] == 8

    manual = profile.resolve_rag_file_limit(hardware, 32)
    assert manual["auto"] is False
    assert manual["max_file_mb"] == 32
    assert manual["max_file_bytes"] == 32 * 1024 * 1024
    assert manual["clamped"] is False

    assert profile.resolve_rag_file_limit(hardware, 999)["max_file_mb"] == 256
    assert profile.resolve_rag_file_limit(hardware, -5)["auto"] is True
    assert profile.resolve_rag_file_limit(hardware, "no")["auto"] is True


def test_ui_payload_exposes_legacy_gui_keys():
    hardware = profile.build_profile(
        total_ram_gb=16.0, logical_cores=8, cpu_mhz=3600
    )
    payload = profile.ui_payload(hardware)

    assert payload["ram_total_gb"] == 16.0
    assert payload["tier"] == "balanced"
    assert payload["recommended_model_id"] == "qwen2.5-coder-7b"
    assert payload["recommended_model_tps"] > 5.0
    assert payload["context_limits"]["recommended"] == 4096
    assert payload["rag_limits"]["max_file_mb"] == 8
    assert payload["available_models"]
    assert payload["catalog"][0]["license"]
    assert profile.summary_lines(payload)
