from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    azure_subscription_ids: str = ""
    arg_result_limit: int = 1000
    database_path: str = "data/driftwatch.db"
    entra_tenant_id: str = ""
    entra_spa_client_id: str = ""
    entra_api_client_id: str = ""
    entra_api_scope: str = ""
    entra_api_client_secret: str = ""
    iac_principal_ids: str = ""
    baseline_api_key: str = ""
    event_grid_webhook_key: str = ""
    cosmos_endpoint: str = ""
    cosmos_database: str = "driftwatch"
    cosmos_container: str = "records"
    license_key: str = ""
    license_public_key: str = ""
    tfstate_storage_account: str = ""
    tfstate_container: str = "tfstate"
    tfstate_blob_name: str = "terraform.tfstate"
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @property
    def subscription_ids(self) -> list[str]:
        return [x.strip() for x in self.azure_subscription_ids.split(",") if x.strip()]

    @property
    def iac_id_set(self) -> set[str]:
        return {x.strip().casefold() for x in self.iac_principal_ids.split(",") if x.strip()}


settings = Settings()
