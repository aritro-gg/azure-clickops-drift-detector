def resource_is_in_scopes(resource_id: str, scope_ids: set[str]) -> bool:
    normalized_id = resource_id.strip("/").casefold()
    if not normalized_id:
        return False

    segments = normalized_id.split("/")
    prefix = ""
    for segment in segments:
        prefix = f"{prefix}/{segment}"
        if prefix in scope_ids:
            return True
    return False
