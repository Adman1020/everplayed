# Privacy

Everplayed is software you run on your own computer or server. There is no Everplayed company, account or central service,
and the people who make it receive nothing from your copy: no history, no sign-ins, no usage figures.

**What it stores.** Your listening and watching history, your settings, and the sign-ins you give it, in a database on
your own machine. It stays there until you delete it.

**What it sends, and to whom.** Only what's needed for the features you turn on, straight from your machine:

- **Services you connect** (such as Spotify, Plex, Jellyfin, Emby, ListenBrainz, Simkl and Last.fm) are asked for your history.
- **Picture lookups** send the names and IDs of artists, albums, films and shows to Plex, MusicBrainz, the Cover Art Archive,
  Wikimedia and TVmaze. They're never told when you played something. You can turn this off in Settings.
- **Alerts** go to the service you choose.
- **Cloud backups** go to your own Google Drive, OneDrive or Dropbox, using an app you registered yourself.

**Google Drive.** If you connect it, Everplayed only asks for access to files it creates (`drive.file`). It uses that to save
backups of your history, list them and delete old ones. It can't see your other files. Nothing from your Google account is
shared with anyone or used for anything else. To end it, press Disconnect in Settings, and remove the app at
[myaccount.google.com/connections](https://myaccount.google.com/connections).

**Deleting your data.** Delete Everplayed's data folder. Backups in cloud storage are yours to delete there.

Questions: [open an issue](https://github.com/Adman1020/everplayed/issues).
