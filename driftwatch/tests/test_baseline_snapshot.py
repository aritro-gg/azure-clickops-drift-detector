from app.database import get_baseline_snapshot, initialize_database, replace_baselines


def test_baseline_replace_records_pipeline_provenance(tmp_path):
    database_path = str(tmp_path / "driftwatch.db")
    initialize_database(database_path)

    imported = replace_baselines(
        [{
            "resource_id": "/subscriptions/s/resourceGroups/r/providers/Microsoft.Compute/disks/d",
            "resource_type": "azurerm_managed_disk",
            "source_address": "azurerm_managed_disk.d",
            "expected": {"disk_size_gb": 64},
        }],
        database_path,
        source_revision="0123456789abcdef",
        pipeline_run_id="build-123",
    )

    snapshot = get_baseline_snapshot(database_path)
    assert imported == 1
    assert snapshot is not None
    assert snapshot["resource_count"] == 1
    assert snapshot["source_revision"] == "0123456789abcdef"
    assert snapshot["pipeline_run_id"] == "build-123"
