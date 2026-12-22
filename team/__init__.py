"""LinkGuard for a team: logins and roles, scheduled scans with email alerts, SharePoint and Google Drive.

None of this gets in the way of one person on one laptop: with no accounts and the server on localhost there is
no login at all (see access.py). Everything here is stored in workspace/team.db (store.py).

    accounts.py     people, passwords, sign-in, invite links
    access.py       which role may call what; checked for every /api/ request
    schedules.py    when a scan runs, and what is new compared with its previous run
    scheduler.py    the background worker that runs due scans and sends the alerts
    mail.py         sending email (SMTP or Microsoft 365) and the text of the messages
    connections.py  saved SharePoint / Google Drive connections and the local copy that gets scanned
    library.py      putting approved fixes back into SharePoint / Google Drive, with undo
    sources/        the two services' own APIs
    api.py          the HTTP routes
    cli.py          python -m team.cli: accounts from the command line (for example a forgotten admin password)
"""
