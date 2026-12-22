# LinkGuard for a team

On one person's computer nothing changes: `start.bat`, no login, and nobody else can reach it. This page is for

- [letting other people in](#let-other-people-in), with logins and roles,
- [scans on a schedule](#scans-on-a-schedule) with [emails](#email) when links break,
- scanning company libraries: [Connect SharePoint](#connect-sharepoint) and [Connect Google Drive](#connect-google-drive).

Schedules, email and connected libraries also work on a single computer without logins.

> **Not tried on the real services yet.** Sending through Microsoft 365 or Gmail, SharePoint and Google Drive were built
> from Microsoft's and Google's documentation and tested against small stand-ins of those services. Nobody has run them
> with a real account so far. [The list of what to look at first](#not-tried-on-the-real-services-yet) is at the end.

## Let other people in

1. Copy `settings.example.json` to `settings.json` and change these lines (delete the ones you don't need):
   ```json
   {
     "host": "0.0.0.0",
     "allowed_roots": ["D:/Shared/HR", "D:/Shared/IT"],
     "https_cert": "D:/certs/linkguard.pem",
     "https_key": "D:/certs/linkguard.key"
   }
   ```
   `host` makes LinkGuard answer other computers too, `allowed_roots` lists the folders people may scan, and the last two
   are a certificate for its name. If you have a web server already, see [the next part](#behind-a-web-server) instead.
2. Start LinkGuard in a console window. As long as nobody has an account, it prints a **setup code** there. Open
   LinkGuard in a browser and create the first admin account with that code.
3. Invite the others under Settings, People. Each person gets a link for choosing a password. LinkGuard emails it when
   [email](#email) is set up; if not, copy the link and send it yourself. It works once, for 7 days.

Once the first account exists, everybody needs to sign in. For later starts no console is needed, so Task Scheduler, a
service or Docker can start it.

### Behind a web server

Leave `host` at `127.0.0.1` and tell LinkGuard the address people use:
```json
{ "public_url": "https://linkguard.acme.com", "allowed_roots": ["D:/Shared/HR"] }
```
For nginx:
```nginx
location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 600s;          # putting many fixes into SharePoint takes longer than the usual 60 seconds
    client_max_body_size 500m;        # uploaded documents; the usual limit is 1 MB
}
```
- **Set `public_url` before the web server points at LinkGuard.** Without it LinkGuard believes it runs for one person,
  who needs no login. It refuses requests that visibly come from elsewhere, but a web server can hide that.
- LinkGuard believes `X-Forwarded-For` and `X-Forwarded-Proto` only when they come from its own computer. If the web
  server runs on another one, set `"host": "0.0.0.0"` and `"trusted_proxies": "10.0.0.5"` (its address).

### Docker

```
docker build -t linkguard .
docker run -d --name linkguard --restart unless-stopped -p 127.0.0.1:8000:8000 \
    -v /srv/docs:/docs:ro -v linkguard-data:/app/workspace -v $PWD/settings.json:/app/settings.json:ro linkguard
docker logs linkguard        # shows the setup code
```
with `"allowed_roots": ["/docs"]` and `"public_url"` in `settings.json`. A web server on the same machine reaches the
container from Docker's own network, so also set `"trusted_proxies": "172.17.0.1"` (see the address with
`docker network inspect bridge`). Leave out `:ro` after `/docs` if LinkGuard should put fixes into those files.

## Who may do what

| Role | May |
|---|---|
| viewer | See all scans and download reports |
| reviewer | Also start scans, approve fixes, put them into the documents, and set up schedules |
| admin | Also manage people, connections and email, and see the activity log |

- Everybody who can sign in sees **every** scan, whoever started it. A report shows link texts and the sentences around
  them, so only invite people who may read all the documents that get scanned.
- Reviewers can scan the folders in `allowed_roots`, connected libraries, and files they upload. While `allowed_roots` is
  empty, only admins can scan folders of the server.
- The name in the change log is the one of the signed-in person. Nobody can type somebody else's.
- People are signed out after 12 hours without using LinkGuard (`session_hours`), and after 7 days in any case. After
  several wrong passwords they have to wait up to 15 minutes.
- Switching somebody's account off signs them out at once.

**Locked out?** On the computer LinkGuard runs on, in its folder (LinkGuard may keep running):
```
python -m team.cli people                      who has an account
python -m team.cli link asha@acme.com          a link for choosing a new password
python -m team.cli admin asha@acme.com         make this person an admin, with a new account if there is none
python -m team.cli logins-off                  delete all accounts (scans, schedules and connections stay)
```
On Windows use `.venv\Scripts\python` instead of `python`; in Docker put `docker exec -it linkguard` in front.

**For scripts** there is one shared key: set `api_key` and send it in the header `X-API-Key`. It can start scans and read
results. It can't approve or change anything, because nobody could tell later who that was.

## Scans on a schedule

Under Schedules: choose a folder or a connected library, when to scan it, and who gets the email. Three kinds of email:

- **only when links newly broke** (the usual choice): lists what broke since the last scan of this schedule,
- every time there are broken links, or
- after every scan.

How it behaves:

- LinkGuard must be running at that time. If it was not, the missed scan is made up at the next start, once.
- Every link is checked anew. Links that give no answer are tried a second time 10 minutes later before they count as
  broken, so a short outage of a website does not alarm anybody.
- Without an internet connection nothing is reported as broken. The scan is noted as failed instead.
- When a scan fails (the folder is gone, SharePoint refuses the key), one email says so. The next one comes only after it
  has worked again and then fails anew.
- An email that can't be sent is tried again for about 20 hours.
- The last 60 reports of each schedule are kept (`keep_scheduled_reports`). Reports with approved fixes always stay.

## Email

Settings, Email. LinkGuard needs it for alerts, invites and forgotten passwords. "Send a test" shows whether it works.

**Gmail or Google Workspace:** server `smtp.gmail.com`, port 587, STARTTLS, and as password an
[app password](https://support.google.com/accounts/answer/185833), not the normal one. App passwords need 2-Step
Verification, and a company can have them switched off. Google cancels them when the normal password changes.

**Microsoft 365:** choose Microsoft 365, not a mail server. From the end of January 2027 Microsoft
[switches off](https://techcommunity.microsoft.com/blog/exchange/reminder-smtp-auth-basic-authentication-will-be-disabled-by-default-soon/4583078)
sending with a user name and password. LinkGuard sends through Microsoft Graph instead:
1. Register an app in Entra as in [Connect SharePoint](#connect-sharepoint), steps 1 and 2. It can be the same app.
2. Give it the application permission **Mail.Send** and grant admin consent.
3. Enter the tenant ID, client ID, client secret and the mailbox to send from. It has to be a real or shared mailbox.

`Mail.Send` lets the app send as **every** mailbox in the company. To limit it to one, an Exchange admin can use
[RBAC for Applications](https://learn.microsoft.com/en-us/exchange/permissions-exo/application-rbac) and then take the
consent in Entra away again.

**Any other mail server:** its name, port and kind of encryption, with or without a user name. LinkGuard never sends a
password to another computer without encryption.

## Connect SharePoint

LinkGuard signs in as an app, so it needs no person's password. This takes about ten minutes for somebody who is an
administrator in [Microsoft Entra](https://entra.microsoft.com).

1. **App registrations, New registration.** Name it LinkGuard, leave the redirect address empty, Register. On the page that
   opens, copy the **Application (client) ID** and the **Directory (tenant) ID**.
2. **Certificates & secrets, New client secret.** Copy its **Value** right away: it is shown only once, and the "Secret ID"
   next to it is not it. A secret lives 24 months at most. Put a reminder in your calendar, because LinkGuard can't scan
   once it has expired.
3. **API permissions, Add a permission, Microsoft Graph, Application permissions:**
   - `Sites.Read.All` if LinkGuard should only read, or
   - `Sites.ReadWrite.All` if it should also put approved fixes into the documents.

   Then **Grant admin consent**. Without it nothing works.
4. In LinkGuard: Settings, Connections, Add a library, SharePoint. Enter the three values and the address of the site,
   just as it is in the browser. Leave Library empty for the site's normal "Documents".

These permissions open every site of the company to the app, though LinkGuard only looks at the library you entered. To
give it one site only, choose `Sites.Selected` in step 3. An administrator then has to grant it that site with one
[request to Graph](https://learn.microsoft.com/en-us/graph/permissions-selected-overview):
`POST https://graph.microsoft.com/v1.0/sites/{site-id}/permissions` with
`{"roles": ["write"], "grantedToIdentities": [{"application": {"id": "CLIENT ID", "displayName": "LinkGuard"}}]}`.
Microsoft's documentation does not say whether everything LinkGuard uses works with that.

OneDrive for Business works the same way: use the address of the person's OneDrive. Microsoft's separate clouds for
governments and China are not supported.

## Connect Google Drive

LinkGuard uses a service account, a robot with its own email address. It sees only what people share with that address.

1. In [Google Cloud](https://console.cloud.google.com) create a project, or choose one. Under APIs & Services, Library,
   switch on the **Google Drive API** and the **Google Docs API**.
2. Under IAM & Admin, Service accounts, create one. It needs no roles.
3. Click its email address, then **Keys, Add key, Create new key, JSON**. The browser downloads a file, which can't be
   downloaded again. If Google says that creating keys is blocked, which is the normal state of organisations made after
   May 2024, an Organization Policy Administrator has to allow it for this project
   ([constraint `iam.disableServiceAccountKeyCreation`](https://docs.cloud.google.com/iam/docs/keys-create-delete)).
4. In Drive, share the folder or shared drive with the robot's email address: as **Viewer** if LinkGuard should only read,
   as **Editor** if it should also put fixes back. Google counts the robot as somebody outside the company. If sharing
   with outsiders is switched off, a Workspace admin can allow it under Apps, Google Workspace, Drive and Docs, Sharing
   settings.
5. In LinkGuard: Settings, Connections, Add a library, Google Drive. Paste the whole content of the key file and the
   address of the folder. Then delete the downloaded file: whoever has it can open what the robot can open.

Google Docs, Sheets and Slides are scanned as well. Forms, drawings and shortcuts are left out.

## What happens in a connected library

- LinkGuard downloads the documents it can read into its own folder (`workspace/mirrors`) and scans them there. After the
  first time it only fetches what changed. Other files are only listed, so that links to them can be checked.
- Documents over 100 MB (`library_max_file_mb`) and those that SharePoint or Drive refuses to hand out are listed in the
  report as skipped, with the reason.
- Links from any scan into a connected library are looked up in that library, so a document behind a login is not
  called broken. A link to a document that was moved gets its new place as a suggestion for a person to check.

**Putting fixes back** is off until an admin ticks "Allow putting fixes back" for that connection. A reviewer can then use
the same Replace and Undo buttons as for a folder:

- A document that somebody changed since the scan is left alone. Scan again to fix the new version.
- Word, PowerPoint, Excel and other files are saved as a new version. SharePoint and Drive keep the old one in their
  version history (Drive for 30 days), and LinkGuard keeps a copy too, for Undo.
- In a Google Doc only the address behind the link changes, also while others are writing in it.
- In Google Sheets and Slides links have to be changed by hand. LinkGuard lists which ones.

## What is kept where

Everything is in the folder `workspace`. Back up all of it, and let only the account that runs LinkGuard read it.

| | |
|---|---|
| `team.db` | accounts (passwords only as scrypt hashes), schedules, email settings, connections, activity log |
| `secret.key` | the key that encrypts the saved mail password, SharePoint secret and Google key in `team.db` |
| `mirrors/` | copies of the documents in connected libraries; removed with the connection |
| `runs/` | reports, fixed copies, and the originals that Undo needs |
| `uploads/` | files people uploaded for a scan |
| `linkguard.db`, `snapshots.db` | what earlier scans found, and saved copies of web pages that worked |

Instead of `secret.key` you can put a long random text into the environment variable `LINKGUARD_SECRET_KEY`. A stolen copy
of `team.db` alone is then useless for getting into SharePoint, Drive or the mailbox. If the key is lost, those three
have to be entered again; nothing else is affected.

## All settings for this page

| In `settings.json` | Means | Normally |
|---|---|---|
| `host`, `port` | where LinkGuard listens (also `LINKGUARD_HOST`, `LINKGUARD_PORT`) | `127.0.0.1`, `8000` |
| `public_url` | the address people use; it goes into emails (also `LINKGUARD_PUBLIC_URL`) | empty |
| `https_cert`, `https_key` | certificate (with its chain) and private key, as PEM files | empty |
| `trusted_proxies` | addresses of web servers in front of LinkGuard, with commas between them | `127.0.0.1` |
| `allowed_roots` | folders people may scan | empty |
| `allow_replace_originals` | on a server: may approved fixes go into the original files of `allowed_roots`? | no |
| `api_key` | the shared key for scripts (also `LINKGUARD_API_KEY`) | empty |
| `session_hours` | sign people out after this many hours without use | 12 |
| `keep_scheduled_reports` | reports kept per schedule | 60 |
| `library_max_file_mb` | larger documents of connected libraries are skipped | 100 |

## Not tried on the real services yet

What the stand-ins can't show, in the order in which it would turn up:

1. **Permissions.** Whether `Sites.Read.All`, `Sites.ReadWrite.All` and `Mail.Send` really cover every call, and whether
   `Sites.Selected` is enough.
2. **Office files coming back from SharePoint.** It may add its own properties to a saved file. LinkGuard expects that and
   compares with what is stored afterwards.
3. **Documents with a sensitivity label.** Microsoft's documentation says an app can't replace them. LinkGuard should then
   say so and leave them as they are.
4. **Saving into somebody's own Drive.** Robots have no storage of their own at Google. LinkGuard only saves new versions of
   files that belong to somebody else, but Google does not say whether that counts. If it refuses, keep the folder in a
   shared drive.
5. **Speed limits** of both services with tens of thousands of documents. LinkGuard waits as long as they ask it to.

Try a small library with copies of documents first, with "Allow putting fixes back" off, and look at the report.
