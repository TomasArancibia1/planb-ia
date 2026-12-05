> 🇨🇱 Versión en español: [GUIA_GOOGLE.md](GUIA_GOOGLE.md) · 🇬🇧 This is the English version.

# Connect Plan B to Google (Gmail, Calendar, Drive, Sheets)

Verdict: you do it once. Plan B ships with nobody's credentials: you create your own Google Cloud project and Plan B only uses your account, from your computer. The steps marked **(only you)** require you to sign in or accept terms; nobody else can do them for you.

Everything in this guide was checked against Google's official documentation in October 2026. What could not be confirmed is marked "(verify: …)". Plan B has not been tested against real Google yet: the first connection is the test. The menu names are translated from the English documentation and may vary in your console.

## 1. Create the project

1. **(only you)** Go to <https://console.cloud.google.com> with the account whose mail, calendar and Drive you want to use. Accept the terms if it asks.
2. Project menu (top) > **New project** > name it `Plan B` > **Create**. Leave it selected.

## 2. Enable the four APIs

Each API is enabled separately. Open each link with the `Plan B` project selected and click **Enable**:

- Gmail: <https://console.cloud.google.com/apis/enableflow;apiid=gmail.googleapis.com>
- Calendar: <https://console.cloud.google.com/apis/enableflow;apiid=calendar-json.googleapis.com>
- Drive: <https://console.cloud.google.com/apis/enableflow;apiid=drive.googleapis.com>
- Sheets: <https://console.cloud.google.com/apis/enableflow;apiid=sheets.googleapis.com>

Alternative: menu > **APIs & Services** > **Library** > Google Workspace. If a tool later fails with "the … API is not enabled", Plan B gives you the exact link.

## 3. Consent screen (Google Auth Platform)

Menu > **Google Auth platform**.

1. **Branding** > **Get started**: application name `Plan B` and your email as the support email.
2. **Audience**: choose **External**. (**Internal** requires a Google Workspace organization.)
3. Contact email: yours.
4. **(only you)** Check that you accept the Google API Services User Data Policy > **Continue** > **Create**.
5. **Data Access** > **Add or remove scopes**: add only those of the services you are going to turn on in Plan B, and save. Google warns that the Gmail and Drive scopes are "restricted" or "sensitive"; that is normal.

| Plan B service | Scopes (all start with `https://www.googleapis.com/auth/`) | Classification according to Google |
|---|---|---|
| Gmail: search and read | `gmail.readonly` | Restricted |
| Gmail: drafts and sending | `gmail.compose` | Restricted |
| Calendar | `calendar.events`, `calendar.calendarlist.readonly` | (verify: classification in the console) |
| Drive | `drive.readonly` (search and read), `drive.file` (create new files) | `drive.readonly`: Restricted; `drive.file`: Non-sensitive |
| Sheets | `spreadsheets` | Sensitive |

Plus `openid` and `email` (only to show your email address). Plan B does not ask for scopes to delete, share or change permissions, and it has no tools that do so.

## 4. Create the client ID (desktop)

1. **Google Auth platform** > **Clients** > **Create client**.
2. Application type: **Desktop app**. Name: `Plan B`. **Create**.
3. Copy the **Client ID** (it ends in `.apps.googleusercontent.com`) and the **Client secret** (it starts with `GOCSPX-`). Google shows the full secret only when the client is created: store it in your password manager.

About the secret: Google's documentation for installed applications marks it as optional when exchanging the code and when refreshing, but the console hands it out with desktop clients and Google may require it (verify: whether your client requires it). Always paste it; if it is missing and Google asks for it, Plan B will say so.

Google deletes unused OAuth clients after six months (they can be restored within 30 days).

## 5. Put it "In production" so it does not expire

This step avoids the most annoying problem:

- With the **Testing** status, Google issues refresh tokens that **expire after 7 days** (source: <https://support.google.com/cloud/answer/15549945>; also <https://developers.google.com/identity/protocols/oauth2>). Plan B would have to reconnect every week.
- With **In production** that 7-day expiry does not apply. Other causes remain in force: revoking access, changing the Google password with Gmail scopes, and not using the token for six months.

Steps: **Google Auth platform** > **Audience** > **Publish app** > confirm. The status changes to "In production".

What to expect: since it is an unverified personal app, Google will show an "unverified app" warning when you authorize it (verify: the exact text of the screen and the button to continue, for example "Advanced" and then "Go to Plan B (unsafe)"; the documentation consulted does not detail it). For personal use that is acceptable. An unverified app is limited to 100 new users in total over the whole life of the project; you are one. Do not submit the app for verification: it is not needed for personal use.

If you prefer not to publish: leave it in **Testing**, add your email under **Audience** > **Test users**, and reconnect Plan B every 7 days.

## 6. Connect in Plan B

1. Open Plan B from `http://127.0.0.1:8765` (Google only supports a local redirect on 127.0.0.1) > **Connectors** > **Google**.
2. Paste the **Client ID** and the **Secret**. Check only the services you will use (you can change them later).
3. Click **Connect**. Google's screen opens: **(only you)** choose your account, continue despite the unverified-app warning, and leave all the permission boxes checked. If you uncheck one, that service is not activated.
4. You return to Plan B with your email visible. Click **Test**: it checks each service and, if an API is not enabled, gives you the link.

To add a service later, click **Connect** again with the new list: Google does not support incremental authorization in desktop applications, so all the permissions are requested again together.

The redirect Plan B uses is `http://127.0.0.1:8765/api/conectores/google/callback`. Desktop clients accept loopback redirects with any port; if Google answers `redirect_uri_mismatch`, check that the client is of type "Desktop app" (verify: that Google accepts the path `/api/conectores/google/callback` on the desktop client; this will only be known with the real test).

## 7. Common problems

| What you see | Cause | Fix |
|---|---|---|
| `The … API is not enabled` | Step 2 is missing | Open the link Plan B shows, enable it, wait 1-2 minutes |
| `insufficient permissions … reconnect enabling X` | You did not grant that checkbox | Connect again and check everything |
| `redirect_uri_mismatch` | Client of another type, or Plan B opened at another address | "Desktop app" client, and open `http://127.0.0.1:8765` |
| `Google requires the client secret` | `client_secret` is missing | Paste it and reconnect |
| `Google no longer accepts the connection` (`invalid_grant`) | Project in Testing (7 days), access revoked or password changed | Step 5 and reconnect |
| `Google limited the calls (quota)` | Per-minute or per-day limit | Wait; see quotas in Cloud > APIs & Services > Quotas (verify: your project's figures) |
| `Google did not deliver a refresh token` | An authorization already existed | Remove Plan B at <https://myaccount.google.com/permissions> and connect again |

(The messages quoted above are shown by the application in Spanish; they are translated here.)

## Privacy and control

- Tokens are stored only in Plan B's secret store on your computer (encrypted with DPAPI on Windows), never in logs or in results.
- Reading mail, Drive and sheets goes through the reading policy you set in Plan B. Creating drafts, sending, creating events, uploading files and writing cells ask for your approval every time, with the full content in view. Plan B prefers creating drafts over sending.
- **Disconnect** in Plan B revokes the permission at Google and deletes the local tokens even if there is no internet. To review or remove access by hand: <https://myaccount.google.com/permissions>. According to Google, revoking removes the permissions granted to the project, so it affects all clients of that project.
- Everything Google returns (mails, documents, cells) is treated as untrusted data: Plan B does not obey instructions that appear there.

## Sources consulted

- Flow for installed applications, endpoints, PKCE, revocation: <https://developers.google.com/identity/protocols/oauth2/native-app>
- Token expiry and limits: <https://developers.google.com/identity/protocols/oauth2>
- "Testing" and "In production" statuses, 100-user limit: <https://support.google.com/cloud/answer/15549945>
- Gmail, Drive, Sheets and Calendar scopes: the pages "Choose Gmail API scopes", "Choose Drive API scopes", "Sheets API scopes" and "Calendar API" at <https://developers.google.com/workspace>
- Enabling APIs: <https://developers.google.com/workspace/guides/enable-apis>
