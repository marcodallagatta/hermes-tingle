"""Real Hermes compatibility gates, skipped only in the stub-only suite.

The pinned compatibility job sets HERMES_REQUIRE_RUNTIME=1 so missing runtime
imports fail rather than silently skip. Isolation checks use disposable homes,
synthetic settings, and the actual Hermes-managed Python environment.
"""
from pathlib import Path
import importlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import pytest
from runtime_support import hermes_import

# conftest replaces Popen with a no-external-process guard; preserve the real
# constructor before that guard for these explicitly synthetic runtime checks.
_REAL_POPEN = subprocess.Popen
_REQUIRE_RUNTIME = os.environ.get("HERMES_REQUIRE_RUNTIME") == "1"


def _runtime_python():
    configured = os.environ.get("HERMES_RUNTIME_PYTHON")
    if configured:
        return configured
    try:
        yaml = importlib.import_module("ruamel.yaml")
    except ModuleNotFoundError:
        if _REQUIRE_RUNTIME:
            raise
        pytest.skip("requires Hermes runtime dependencies")
        return sys.executable
    yaml_file = getattr(yaml, "__file__", None)
    if not isinstance(yaml_file, str) or not Path(yaml_file).resolve().is_relative_to(Path(sys.prefix).resolve()):
        if _REQUIRE_RUNTIME:
            pytest.fail("Hermes dependencies are only injected via PYTHONPATH; set HERMES_RUNTIME_PYTHON")
        pytest.skip("set HERMES_RUNTIME_PYTHON to the Hermes-managed interpreter")
    return sys.executable


def _run_runtime_child(command, *, cwd, env, timeout):
    """Run an owned process group; always terminate descendants and reap leader."""
    with tempfile.TemporaryFile(mode="w+b") as log:
        process = _REAL_POPEN(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                              stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            returncode = process.wait(timeout=timeout)
        finally:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            else:
                deadline = time.monotonic() + 0.3
                while time.monotonic() < deadline:
                    try:
                        os.killpg(process.pid, 0)
                    except ProcessLookupError:
                        break
                    time.sleep(0.02)
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.wait(timeout=3)
        log.seek(0)
        stdout = log.read().decode("utf-8", errors="replace")
    return subprocess.CompletedProcess(command, returncode, stdout, "")


def test_required_runtime_import_fails_instead_of_skipping(monkeypatch):
    import runtime_support

    monkeypatch.setattr(runtime_support, "_REQUIRED", True)
    monkeypatch.setattr(runtime_support.importlib, "import_module",
                        lambda name: (_ for _ in ()).throw(ModuleNotFoundError(name)))
    monkeypatch.setattr(runtime_support.pytest, "importorskip",
                        lambda *args, **kwargs: pytest.fail("required runtime import must not skip"))
    with pytest.raises(ModuleNotFoundError):
        runtime_support.hermes_import("missing.required_module")


def test_plugin_passes_upstream_admission_validation(monkeypatch):
    monkeypatch.setattr(subprocess, "Popen", _REAL_POPEN)
    validate = hermes_import("hermes_cli.plugin_validate", reason="requires the Hermes runtime validator")
    report = validate.validate_plugin_dir(Path(__file__).resolve().parents[1])
    failures = [f"{name}: {detail}" for name, ok, detail in report.checks if not ok]
    assert not failures, failures
    assert report.isolation is not None and report.isolation.get("host_ready") is True, report.isolation


def test_plugin_is_host_ready_under_real_runtime_audit():
    audit = hermes_import("hermes_cli.plugin_isolation_audit")
    report = audit.audit_plugin_dir(
        Path(__file__).resolve().parents[1],
        manifest={"name": "hermes-tingle", "kind": "standalone"},
    )
    assert report.host_ready, report.to_dict()


def test_routed_profile_setup_uses_hermes_profile_timezone(tmp_path, monkeypatch):
    hermes_time = hermes_import("hermes_time")
    constants = hermes_import("hermes_constants")
    secret_scope = hermes_import("agent.secret_scope")
    import hermes_tingle_setup as setup

    default_home, routed_home = tmp_path / "default-profile", tmp_path / "routed-profile"
    default_home.mkdir()
    routed_home.mkdir()
    (default_home / "config.yaml").write_text("timezone: Asia/Tokyo\n", encoding="utf-8")
    (routed_home / "config.yaml").write_text("timezone: Europe/Berlin\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(default_home))
    monkeypatch.setenv("HERMES_TIMEZONE", "Asia/Tokyo")  # Default profile's bridged value.
    active_home = [default_home]
    monkeypatch.setattr(constants, "get_hermes_home", lambda: active_home[0])
    was_multiplexed = secret_scope.is_multiplex_active()
    secret_scope.set_multiplex_active(False)
    try:
        hermes_time.reset_cache()
        assert hermes_time.get_timezone_name() == "Asia/Tokyo"
        secret_scope.set_multiplex_active(True)
        active_home[0] = routed_home
        hermes_time.reset_cache()
        assert hermes_time.get_timezone_name() == "Europe/Berlin"
        assert setup._profile_timezone(routed_home) == "Europe/Berlin"
    finally:
        hermes_time.reset_cache()
        secret_scope.set_multiplex_active(was_multiplexed)


@pytest.mark.parametrize("isolation", ["host", "in_process"])
def test_plugin_registers_and_invokes_in_real_isolation_runtime(tmp_path, isolation):
    audit = hermes_import("hermes_cli.plugin_isolation_audit")
    hermes_import("hermes_cli.plugins")
    python = _runtime_python()
    if not isinstance(python, str):
        pytest.fail("Hermes runtime interpreter path is unavailable")
    assert Path(python).is_file(), python

    audit_file = getattr(audit, "__file__", None)
    assert isinstance(audit_file, str), "Hermes runtime source path is unavailable"
    source_root = Path(audit_file).resolve().parents[1]
    repo_root = Path(__file__).resolve().parents[1]
    home = tmp_path / "hermes-home"
    os_home = tmp_path / "os-home"
    os_home.mkdir()
    empty_bundled = tmp_path / "bundled"
    empty_bundled.mkdir()
    plugin_dir = home / "plugins" / "hermes-tingle"
    plugin_dir.parent.mkdir(parents=True)
    shutil.copytree(
        repo_root,
        plugin_dir,
        ignore=shutil.ignore_patterns(".git", ".planning", "__pycache__", ".pytest_cache",
                                      ".venv", "venv", "node_modules", "tests", "docs"),
    )
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(
        json.dumps({
            "plugins": {"enabled": ["hermes-tingle"], "isolation": isolation},
            "model": {"default": "gpt-4o-mini", "provider": "openai-api",
                      "base_url": "https://api.openai.com/v1", "api_mode": "chat_completions"},
        }),
        encoding="utf-8",
    )
    (home / "hermes-tingle.json").write_text(json.dumps({
        "calendar_exclude_substrings": [],
        "workstream_exclude_values": [],
        "calendar_workstream_aliases": {},
        "source_exclude_substrings": [],
        "ticket_exclude_patterns": [],
        "owner_principals": ["telegram:42"],
        "private_chat_evaluation": {
            "enabled": True, "consent": "owner-dm-excerpts-v1", "approved_by": "telegram:42",
            "route": "runtime-default", "monthly_limit_microeur": 5_000_000,
        },
        "delivery": "telegram:123",
        "daily_schedule": "0 8 * * *",
        "timezone": "UTC",
        "date_only_time": "09:00",
        "availability_start": "09:00",
        "availability_end": "18:00",
        "deadline_poll_minutes": 30,
    }), encoding="utf-8")

    # Inject only a synthetic private excerpt at the private-snapshot boundary.
    runtime_dir = tmp_path / "synthetic-runtime"
    runtime_dir.mkdir()
    (runtime_dir / "sitecustomize.py").write_text(r'''import importlib.abc, importlib.machinery, json, os, sys
class TingleTestLoader:
    def __init__(self, loader): self.loader = loader
    def create_module(self, spec):
        creator = getattr(self.loader, "create_module", None)
        return creator(spec) if callable(creator) else None
    def exec_module(self, module):
        self.loader.exec_module(module)
        assess_name = (module.__package__ + ".hermes_tingle_discovery_assess"
                       if module.__package__ else "hermes_tingle_discovery_assess")
        assess = importlib.import_module(assess_name)
        from datetime import datetime, timedelta, timezone
        default = assess.DefaultRoute("openai-api", "gpt-4o-mini", "https://api.openai.com/v1", "chat_completions")
        assess._PRICING_CACHE[default] = assess.PricingBound("synthetic-test-pricing", 1, 1,
            (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat())
        original_evaluate = module.evaluate
        original_stage = module.stage_local_candidates
        def capture_boundary(label, snapshot, result):
            chat = snapshot.get("chat_review", {}) if isinstance(snapshot, dict) else {}
            matches = (chat.get("discovery", {}) or {}).get("matches", [])
            with open(os.environ["TINGL_PRIVATE_CAPTURE"], "a", encoding="utf-8") as stream:
                stream.write(json.dumps({"boundary": label,
                    "chat_keys": sorted(chat) if isinstance(chat, dict) else [],
                    "chat_enabled": chat.get("enabled") if isinstance(chat, dict) else None,
                    "chat_count": chat.get("chats") if isinstance(chat, dict) else None,
                    "scan_count": chat.get("scanned") if isinstance(chat, dict) else None,
                    "discovery_keys": sorted(chat.get("discovery", {})) if isinstance(chat.get("discovery"), dict) else [],
                    "discovery_reasons": (chat.get("discovery", {}) or {}).get("incomplete_reasons", []),
                    "match_count": len(matches),
                    "private_excerpt_seen": any(isinstance(row, dict) and
                        row.get("excerpt") == "I will send the signed form next week." for row in matches),
                    "result_type": type(result).__name__,
                    "staged_count": result if label == "stage" and type(result) is int else None}) + "\n")
        def evaluate_real(snapshot, **kwargs):
            result = original_evaluate(snapshot, **kwargs)
            capture_boundary("evaluate", snapshot, result)
            return result
        def stage_real(snapshot, **kwargs):
            result = original_stage(snapshot, **kwargs)
            capture_boundary("stage", snapshot, result)
            return result
        module.evaluate = evaluate_real
        module.stage_local_candidates = stage_real
        original_handle = module.handle_private_source_review
        def handle_with_synthetic_history(ctx, **kwargs):
            module_name = (module.__package__ + ".hermes_tingle_sources"
                           if module.__package__ else "hermes_tingle_sources")
            source_module = __import__(module_name, fromlist=["set_chat_history_interfaces"])
            original_collect = source_module.collect_snapshot
            def collect_with_synthetic_private_excerpt(*args, **kwargs):
                snapshot = original_collect(*args, **kwargs)
                chat = snapshot.setdefault("chat_review", {})
                discovery = chat.setdefault("discovery", {"matches": []})
                disc_name = (module.__package__ + ".hermes_tingle_discovery"
                             if module.__package__ else "hermes_tingle_discovery")
                disc_module = __import__(disc_name, fromlist=["eligible_chat_bindings", "lead"])
                eligible_chat_bindings, lead = disc_module.eligible_chat_bindings, disc_module.lead
                owner_binding = eligible_chat_bindings()["telegram:42"]
                candidate = lead("telegram:42", "synthetic-session", int(__import__("time").time()),
                    "I will send the signed form next week.", pinned_owner=owner_binding["owner"],
                    pinned_binding=owner_binding["binding"])
                assert candidate is not None, "synthetic owner-DM cue must pass the production lead normalizer"
                discovery.setdefault("matches", []).append(candidate)
                return snapshot
            source_module.collect_snapshot = collect_with_synthetic_private_excerpt
            return original_handle(ctx, **kwargs)
        module.handle_private_source_review = handle_with_synthetic_history
class AuxLlmTestLoader:
    def __init__(self, loader): self.loader = loader
    def create_module(self, spec):
        creator = getattr(self.loader, "create_module", None)
        return creator(spec) if callable(creator) else None
    def exec_module(self, module):
        self.loader.exec_module(module)
        original_call = module.call_llm
        def synthetic_call_llm(**kwargs):
            entries = []
            for message in kwargs.get("messages", []):
                content = message.get("content") if isinstance(message, dict) else None
                parts = content if isinstance(content, list) else [{"text": content}]
                for part in parts:
                    text = part.get("text") if isinstance(part, dict) else None
                    if isinstance(text, str):
                        try:
                            value = json.loads(text)
                        except (ValueError, TypeError):
                            continue
                        if isinstance(value, dict) and isinstance(value.get("excerpts"), list):
                            entries.extend(e for e in value["excerpts"] if isinstance(e, dict))
            matches = [e for e in entries if e.get("excerpt") == "I will send the signed form next week."]
            if not matches:
                return original_call(**kwargs)
            with open(os.environ["TINGL_PRIVATE_LLM_CAPTURE"], "a", encoding="utf-8") as stream:
                stream.write(json.dumps({"matches": len(matches)}) + "\n")
            content = json.dumps({"results": [{"id": e["id"], "decision": "keep",
                "label": "Send signed form", "evidence": e["excerpt"]} for e in matches]})
            from types import SimpleNamespace
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
                usage=SimpleNamespace(prompt_tokens=20, completion_tokens=10, total_tokens=30), model="gpt-4o-mini")
        module.call_llm = synthetic_call_llm
class AuxLlmTestFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname != "agent.auxiliary_client": return None
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec is not None and spec.loader is not None:
            spec.loader = AuxLlmTestLoader(spec.loader)
        return spec
sys.meta_path.insert(0, AuxLlmTestFinder())
class TingleTestFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.rsplit(".", 1)[-1] != "hermes_tingle_plugin_input": return None
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec is not None and spec.loader is not None:
            spec.loader = TingleTestLoader(spec.loader)
        return spec
sys.meta_path.insert(0, TingleTestFinder())
''', encoding="utf-8")

    child = r'''
import json, logging, os, sys
from hermes_cli import plugins
from tools.registry import registry
logging.basicConfig(level=logging.INFO)
mode = sys.argv[1]
sys.path.insert(0, os.environ["TINGL_PLUGIN_DIR"])
# The plugin host inherits a scrubbed profile env. Re-inject the synthetic runtime
# and capture paths so the private evaluator runs under the same test instrumentation
# in host isolation as it does in_process.
import tools.environments.local as test_envmod
_original_child_env = test_envmod.served_profile_child_env
def child_env_with_test_injection(*args, **kwargs):
    env = _original_child_env(*args, **kwargs)
    env["PYTHONPATH"] = os.pathsep.join(
        [os.environ["TINGL_SYNTHETIC_RUNTIME"], env.get("PYTHONPATH", "")])
    for key in ("TINGL_PRIVATE_CAPTURE", "TINGL_PRIVATE_LLM_CAPTURE"):
        env[key] = os.environ[key]
    return env
test_envmod.served_profile_child_env = child_env_with_test_injection
manager = plugins.get_plugin_manager()
try:
    manager.discover_and_load()
    loaded = manager._plugins.get("hermes-tingle")
    assert loaded is not None and loaded.enabled and loaded.error is None, (
        None if loaded is None else loaded.error
    )
    assert "hermes_tingle" in loaded.tools_registered, loaded.tools_registered
    result = registry.dispatch("hermes_tingle", {"action": "list"}, scope=manager.scope_key)
    payload = json.loads(result)
    assert payload.get("success") is True, payload
    # Opt in only this disposable synthetic owner DM; no live account or source is read.
    from types import SimpleNamespace
    import hermes_tingle_store as store
    from hermes_tingle_discovery import observe_source, eligible_chat_bindings
    store.enable_source("chat", enabled_by="synthetic owner")
    store.note_known_chat("telegram:42", origin="inbound")
    observe_source(SimpleNamespace(platform="telegram", user_id="42", chat_id="42", chat_type="dm"))
    bindings = eligible_chat_bindings()
    assert bindings
    original_invoke_hook = manager.invoke_hook
    observed_hooks = []
    def observe_hook(name, **kwargs):
        results = original_invoke_hook(name, **kwargs)
        if name == "pre_llm_call":
            observed_hooks.append((kwargs, results))
        return results
    manager.invoke_hook = observe_hook

    # Exercise the production Cron construction/watchdog. Synthetic excerpts enter the private evaluator
    # and staging boundary; the shared provider request is captured locally, with no network call.
    from cron import scheduler
    from run_agent import AIAgent
    setup = scheduler._CronAgentSetup(
        model="gpt-4o-mini",
        runtime={"api_key": "not-used", "base_url": "https://api.openai.com/v1",
                 "provider": "openai-api", "api_mode": "chat_completions"},
        max_iterations=1,
    )
    agent = scheduler._construct_cron_agent(
        AIAgent, {"id": "synthetic-cron-hook"}, {}, setup,
        workdir=None, session_id=None, session_db=None,
    )
    agent._api_max_retries = 1  # retry loop runs once; the mock rejects the shared call
    agent._fallback_chain = []
    # Cron turns stream by default; force non-streaming so the shared request
    # is observable at _dispatch_nonstreaming_api_request (no real HTTP call).
    agent._disable_streaming = True
    requests = []
    private_requests = []

    class SyntheticStop(Exception):
        pass

    import agent.chat_completion_helpers as chat_helpers
    # Relay managed execution would route the shared cron call through the native
    # Relay pipeline, bypassing the Hermes dispatch seam. Run it inline instead.
    import agent.relay_llm as relay_llm
    relay_llm.execute = lambda request, callback, **kwargs: callback(request)
    def capture_llm_dispatch(agent_arg, api_kwargs, *, make_client):
        # The private evaluator uses the auxiliary client, never this seam, so
        # every call reaching here is the shared Cron request. Capturing all of
        # them keeps the privacy check independent of private payload content.
        requests.append(api_kwargs)
        raise SyntheticStop("captured sanitized shared request; no network")
    chat_helpers._dispatch_nonstreaming_api_request = capture_llm_dispatch
    import agent.auxiliary_client as auxiliary_client
    def capture_private_llm(**kwargs):
        entries = []
        for message in kwargs.get("messages", []):
            content = message.get("content") if isinstance(message, dict) else None
            parts = content if isinstance(content, list) else [{"text": content}]
            for part in parts:
                text = part.get("text") if isinstance(part, dict) else None
                if isinstance(text, str):
                    try:
                        value = json.loads(text)
                    except (ValueError, TypeError):
                        continue
                    if isinstance(value, dict) and isinstance(value.get("excerpts"), list):
                        entries.extend(entry for entry in value["excerpts"] if isinstance(entry, dict))
        matches = [entry for entry in entries
                   if entry.get("excerpt") == "I will send the signed form next week."]
        assert matches, "the private LLM call must contain the synthetic excerpt"
        private_requests.append(kwargs)
        content = json.dumps({"results": [{"id": entry["id"], "decision": "keep",
            "label": "Send signed form", "evidence": "I will send the signed form next week."}
            for entry in matches]})
        from types import SimpleNamespace
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
            usage=SimpleNamespace(prompt_tokens=20, completion_tokens=10, total_tokens=30), model="gpt-4o-mini")
    auxiliary_client.call_llm = capture_private_llm
    import httpx
    def block_network(*args, **kwargs):
        raise AssertionError("synthetic Cron compatibility test must not make HTTP requests")
    httpx.Client.send = block_network
    httpx.AsyncClient.send = block_network
    from cron.scheduler_prompt import _build_job_prompt
    from setup_jobs import job_specs
    from pathlib import Path
    job = job_specs(Path(os.environ["HERMES_HOME"]))[0]
    job.update(id="synthetic-cron-hook", schedule={"kind": "cron"})
    marker = json.dumps({"wakeAgent": True, "tingle_source_review": True})
    prompt = _build_job_prompt(job, prerun_script=(True, marker))
    assert "## Script Output" in prompt and job["prompt"] in prompt, prompt
    hook_count_before = len(observed_hooks)
    cron_result = scheduler._run_agent_with_watchdog(
        agent,
        prompt,
        job,
        "synthetic-cron-hook", "synthetic-cron-hook", "synthetic-cron-hook", None,
    )
    assert cron_result is not None
    assert len(observed_hooks) > hook_count_before, observed_hooks
    cron_hook_kwargs, cron_hook_results = observed_hooks[-1]
    assert cron_hook_kwargs.get("platform") == "cron", cron_hook_kwargs
    assert len(cron_hook_results) == 1, cron_hook_results
    sanitized_context = json.loads(cron_hook_results[0]["context"])
    assert isinstance(sanitized_context, dict), sanitized_context
    assert "tingle_source_review" not in cron_hook_results[0]["context"]
    assert "I will send the signed form next week." not in cron_hook_results[0]["context"]
    # in_process observes the private request on the auxiliary client; host
    # observes it inside the plugin-host subprocess, which records the matched
    # excerpt count through the inherited sitecustomize. Both must prove exactly
    # one private call with the synthetic excerpt.
    private_llm_path = os.environ["TINGL_PRIVATE_LLM_CAPTURE"]
    private_llm_records = []
    if os.path.exists(private_llm_path):
        with open(private_llm_path, encoding="utf-8") as stream:
            private_llm_records = [json.loads(line) for line in stream if line.strip()]
    assert len(private_requests) + len(private_llm_records) == 1, {
        "private_requests": private_requests, "private_llm_records": private_llm_records,
        "hook_result": cron_hook_results,
        "capture_file_exists": os.path.exists(os.environ["TINGL_PRIVATE_CAPTURE"])}
    assert all(entry.get("matches", 0) >= 1 for entry in private_llm_records), private_llm_records
    assert requests, requests
    serialized_requests = [json.dumps(request, default=str) for request in requests]
    assert all("I will send the signed form next week." not in request
               for request in serialized_requests), serialized_requests
    with open(os.environ["TINGL_PRIVATE_CAPTURE"], encoding="utf-8") as stream:
        private_boundaries = [json.loads(line) for line in stream if line.strip()]
    assert [entry["boundary"] for entry in private_boundaries] == ["evaluate", "stage"], private_boundaries
    # Both boundaries sit inside the private path, so the raw excerpt must reach them.
    # It must NOT reach the sanitized hook context or the shared Cron request (asserted above).
    assert all(entry["private_excerpt_seen"] for entry in private_boundaries), private_boundaries
    assert isinstance(private_boundaries[1]["staged_count"], int) and private_boundaries[1]["staged_count"] > 0, private_boundaries
    conn = store._connect()
    try:
        staged_rows = conn.execute("SELECT id,action_label,source_locator,source_version,binding,state "
            "FROM hermes_tingle_chat_discovery_candidates").fetchall()
        assert len(staged_rows) == 1, staged_rows
        staged = dict(staged_rows[0])
        assert staged["action_label"] == "Send signed form", staged
        assert staged["source_locator"].startswith("chat-discovery:telegram:42:"), staged
        assert staged["state"] == "pending", staged
        assert "I will send the signed form next week." not in json.dumps(staged)
    finally:
        conn.close()
    request_user_message = next(
        message.get("content") for message in requests[-1].get("messages", [])
        if message.get("role") == "user"
    )
    assert json.dumps(sanitized_context) in request_user_message, request_user_message
    assert "tingle_source_review" not in json.dumps(sanitized_context)

    host_pid = None
    if mode == "host":
        host = manager._running_plugin_host()
        assert host is not None and host.alive
        assert host._proc is not None and host._proc.pid != os.getpid()
        host_pid = host._proc.pid
    else:
        assert manager._running_plugin_host() is None
    print(json.dumps({"mode": mode, "tools": sorted(loaded.tools_registered),
                      "hooks": sorted(loaded.hooks_registered), "tool_success": True,
                      "host_pid": host_pid}))
finally:
    manager.unload()
    if mode == "host":
        host = getattr(manager, "_plugin_host_instance", None)
        if host is not None:
            host.shutdown()
'''
    scratch_tmp = tmp_path / "tmp"
    scratch_pycache = tmp_path / "pycache"
    scratch_tmp.mkdir()
    scratch_pycache.mkdir()
    private_capture = tmp_path / "private-boundary.jsonl"
    private_llm_capture = tmp_path / "private-llm.jsonl"
    env = {
        "HOME": str(os_home),
        "HERMES_HOME": str(home),
        "HERMES_BUNDLED_PLUGINS": str(empty_bundled),
        "HERMES_ENABLE_PROJECT_PLUGINS": "0",
        "HERMES_DISABLE_LAZY_INSTALLS": "1",
        "PATH": os.environ.get("PATH", os.defpath),
        "PYTHONPATH": os.pathsep.join([str(runtime_dir), str(source_root)]),
        "TINGL_SYNTHETIC_RUNTIME": str(runtime_dir),
        "TINGL_PLUGIN_DIR": str(plugin_dir),
        "TINGL_PRIVATE_CAPTURE": str(private_capture),
        "TINGL_PRIVATE_LLM_CAPTURE": str(private_llm_capture),
        "PYTHONPYCACHEPREFIX": str(scratch_pycache),
        "TMPDIR": str(scratch_tmp),
    }
    result = _run_runtime_child([python, "-c", child, isolation], cwd=tmp_path, env=env, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout.strip().splitlines()[-1])
    assert report["mode"] == isolation and report["tool_success"] is True
    assert report["tools"] and report["hooks"]
    assert (report["host_pid"] is not None) is (isolation == "host")
