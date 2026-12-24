import json
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from azure.core.credentials import TokenCredential
from azure.identity import DefaultAzureCredential

from app.config import settings
from app.terraform import extract_baselines


STORAGE_SCOPE = "https://storage.azure.com/.default"
STORAGE_API_VERSION = "2020-10-02"


def remote_state_configured() -> bool:
    return bool(
        settings.tfstate_storage_account.strip()
        and settings.tfstate_container.strip()
        and settings.tfstate_blob_name.strip()
    )


def fetch_remote_tfstate(
    *,
    storage_account: str | None = None,
    container: str | None = None,
    blob_name: str | None = None,
    credential: TokenCredential | None = None,
    timeout: float = 20.0,
) -> tuple[dict[str, Any], str | None]:
    account = (storage_account if storage_account is not None else settings.tfstate_storage_account).strip()
    cont = (container if container is not None else settings.tfstate_container).strip()
    blob = (blob_name if blob_name is not None else settings.tfstate_blob_name).strip().lstrip("/")
    if not account or not cont or not blob:
        raise ValueError(
            "Configure TFSTATE_STORAGE_ACCOUNT, TFSTATE_CONTAINER, and TFSTATE_BLOB_NAME."
        )

    cred = credential or DefaultAzureCredential()
    owns_cred = credential is None
    try:
        token = cred.get_token(STORAGE_SCOPE).token
    finally:
        if owns_cred and hasattr(cred, "close"):
            cred.close()

    encoded_blob = quote(blob, safe="/")
    url = f"https://{account}.blob.core.windows.net/{quote(cont)}/{encoded_blob}"
    request = Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "x-ms-version": STORAGE_API_VERSION,
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            etag = response.headers.get("ETag")
            payload = json.load(response)
    except HTTPError as exc:
        raise RuntimeError(
            f"Unable to read remote tfstate blob (HTTP {exc.code}). "
            "Verify the app identity has Storage Blob Data Reader on the state container."
        ) from exc
    except (URLError, OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Unable to load remote tfstate blob: {exc}") from exc

    if not isinstance(payload, dict):
        raise RuntimeError("Remote tfstate blob is not a JSON object.")
    return payload, etag


def extract_remote_baselines(
    *,
    credential: TokenCredential | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    state, etag = fetch_remote_tfstate(credential=credential)
    baselines = extract_baselines(state)
    serial = state.get("serial")
    revision = f"serial-{serial}" if serial is not None else etag
    return baselines, revision
