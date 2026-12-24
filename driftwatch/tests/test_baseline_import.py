import io
import json

import app.baseline_import as baseline_import


def test_importer_streams_a_sanitized_baseline_snapshot(monkeypatch, capsys):
    state = {
        "values": {
            "root_module": {
                "resources": [{
                    "address": "azurerm_linux_virtual_machine.app",
                    "mode": "managed",
                    "type": "azurerm_linux_virtual_machine",
                    "values": {
                        "id": "/subscriptions/s/resourceGroups/r/providers/Microsoft.Compute/virtualMachines/app",
                        "size": "Standard_D2s_v5",
                        "admin_password": "must-not-be-published",
                    },
                }],
            },
        },
    }
    captured = {}

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["payload"] = json.loads(request.data)
        captured["authorization"] = request.get_header("Authorization")
        captured["timeout"] = timeout
        return Response()

    monkeypatch.setattr(baseline_import, "urlopen", fake_urlopen)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(state)))
    monkeypatch.setattr(
        "sys.argv",
        [
            "baseline_import",
            "--state-json",
            "-",
            "--endpoint",
            "https://drift.example.com/api/baselines",
        ],
    )
    monkeypatch.setenv("BASELINE_API_KEY", "pipeline-key")
    monkeypatch.setenv("SOURCE_REVISION", "commit-123")
    monkeypatch.setenv("PIPELINE_RUN_ID", "run-456")

    assert baseline_import.main() == 0

    assert captured["url"] == "https://drift.example.com/api/baselines"
    assert captured["authorization"] == "Bearer pipeline-key"
    assert captured["timeout"] == 30
    assert captured["payload"]["source_revision"] == "commit-123"
    assert captured["payload"]["pipeline_run_id"] == "run-456"
    assert captured["payload"]["resources"][0]["expected"] == {"vm_size": "Standard_D2s_v5"}
    assert "must-not-be-published" not in json.dumps(captured["payload"])
    assert "Imported 1 Terraform resource baselines" in capsys.readouterr().out
