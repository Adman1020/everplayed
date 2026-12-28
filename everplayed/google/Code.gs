// Saves Everplayed's backups in your Google Drive. It runs in your own Google account, and nobody else is involved.
// It can only see files it made itself, and it only touches backups in its own folder.

// Everplayed sends this with every request. Anyone without it is turned away, even if they find the web address.
const KEY = "PUT-KEY-HERE";
const FOLDER = "Everplayed";
const BACKUP = /^everplayed-backup-\d{4}-\d{2}-\d{2}\.zip$/;
const FILES = "https://www.googleapis.com/drive/v3/files";

function doGet() {
  return ContentService.createTextOutput("The Everplayed backup script is running.");
}

function doPost(request) {
  let answer;
  try {
    const ask = JSON.parse(request.postData.contents);
    if (ask.key !== KEY) throw new Error("wrong key");
    if (ask.action === "check") answer = { folder: folder() };
    else if (ask.action === "list") answer = { files: list() };
    else if (ask.action === "upload") answer = { url: upload(ask.name, ask.size) };
    else if (ask.action === "remove") answer = { removed: remove(ask.id) };
    else throw new Error("unknown action");
  } catch (error) {
    answer = { error: String(error.message || error) };
  }
  return ContentService.createTextOutput(JSON.stringify(answer)).setMimeType(ContentService.MimeType.JSON);
}

// Opens a place to upload one backup. Everplayed then sends the file straight to Google.
function upload(name, size) {
  if (!BACKUP.test(name)) throw new Error("not a backup");
  const reply = drive("post", "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable",
    { name: name, parents: [folder()] }, { "X-Upload-Content-Type": "application/zip", "X-Upload-Content-Length": String(size) });
  const headers = reply.getHeaders();
  return headers["Location"] || headers["location"];
}

function list() {
  const query = encodeURIComponent("'" + folder() + "' in parents and trashed = false");
  return JSON.parse(drive("get", FILES + "?pageSize=1000&fields=files(id,name,size)&q=" + query).getContentText()).files;
}

function remove(id) {
  const file = JSON.parse(drive("get", FILES + "/" + encodeURIComponent(id) + "?fields=name").getContentText());
  if (!BACKUP.test(file.name)) throw new Error("not a backup");
  drive("delete", FILES + "/" + encodeURIComponent(id));
  return true;
}

// Remembered by its ID, so you can rename the folder or move it anywhere in your Drive.
function folder() {
  const memory = PropertiesService.getScriptProperties(), known = memory.getProperty("folder");
  if (known) {
    const reply = drive("get", FILES + "/" + known + "?fields=trashed", null, null, true);
    if (reply.getResponseCode() === 200 && !JSON.parse(reply.getContentText()).trashed) return known;
  }
  const made = JSON.parse(drive("post", FILES + "?fields=id",
    { name: FOLDER, mimeType: "application/vnd.google-apps.folder" }).getContentText());
  memory.setProperty("folder", made.id);
  return made.id;
}

function drive(method, url, body, headers, mayFail) {
  const options = { method: method, muteHttpExceptions: true,
    headers: Object.assign({ Authorization: "Bearer " + ScriptApp.getOAuthToken() }, headers || {}) };
  if (body) Object.assign(options, { contentType: "application/json", payload: JSON.stringify(body) });
  const reply = UrlFetchApp.fetch(url, options);
  if (reply.getResponseCode() >= 400 && !mayFail) throw new Error("Google Drive said: " + reply.getContentText().slice(0, 400));
  return reply;
}
