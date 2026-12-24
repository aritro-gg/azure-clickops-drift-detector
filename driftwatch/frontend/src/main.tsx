import React from 'react';
import { createRoot } from 'react-dom/client';
import { PublicClientApplication, type Configuration } from '@azure/msal-browser';
import { MsalProvider } from '@azure/msal-react';
import App from './App';

interface AuthConfig {
  enabled: boolean;
  tenant_id: string;
  spa_client_id: string;
  api_scope: string;
}

async function start(): Promise<void> {
  const response = await fetch('/api/auth/config');
  if (!response.ok) {
    throw new Error('Could not load Microsoft Entra sign-in configuration.');
  }
  const config = (await response.json()) as AuthConfig;
  if (!config.enabled) {
    throw new Error(
      'Set ENTRA_TENANT_ID, ENTRA_SPA_CLIENT_ID, ENTRA_API_CLIENT_ID, ENTRA_API_SCOPE, ENTRA_API_CLIENT_SECRET, and AZURE_SUBSCRIPTION_IDS. Register this app URL as a SPA redirect URI, then restart the app.',
    );
  }

  const msalConfig: Configuration = {
    auth: {
      clientId: config.spa_client_id,
      authority: `https://login.microsoftonline.com/${config.tenant_id}`,
      redirectUri: window.location.origin,
    },
    cache: {
      cacheLocation: 'sessionStorage',
    },
  };
  const instance = new PublicClientApplication(msalConfig);
  await instance.initialize();
  const redirectResult = await instance.handleRedirectPromise();
  if (redirectResult?.account) {
    instance.setActiveAccount(redirectResult.account);
  } else if (!instance.getActiveAccount() && instance.getAllAccounts().length > 0) {
    instance.setActiveAccount(instance.getAllAccounts()[0]);
  }

  createRoot(document.getElementById('root')!).render(
    <React.StrictMode>
      <MsalProvider instance={instance}>
        <App apiScope={config.api_scope} />
      </MsalProvider>
    </React.StrictMode>,
  );
}

start().catch((error: unknown) => {
  const root = document.getElementById('root');
  if (!root) return;
  const message = error instanceof Error ? error.message : 'The app could not start.';
  const page = document.createElement('main');
  page.className = 'auth-error';
  const heading = document.createElement('h1');
  heading.textContent = 'Drift Detector is unavailable';
  const description = document.createElement('p');
  description.textContent = message;
  page.append(heading, description);
  root.replaceChildren(page);
});
