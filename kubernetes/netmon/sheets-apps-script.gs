// Receives rows from netmon (kubernetes/netmon/netmon.py) and appends them to this spreadsheet.
//
// Setup, once:
//  1. Create a Google Sheet, then Extensions > Apps Script. Replace the editor's contents with this
//     file and set TOKEN to the same value as the netmon-sheets Secret's "token" key.
//  2. Deploy > New deployment > type "Web app". Execute as: Me. Who has access: Anyone.
//     Authorize it, then copy the web app URL (ends in /exec) into the Secret's "url" key.
//  3. File > Settings in the sheet: set the time zone to the one you want the timestamps shown in.
// Tabs ("Speed tests", "Hourly", "Loss events") and their header rows are created on first use.
// After editing this script, deploy again via Deploy > Manage deployments > Edit > New version
// so the URL stays the same.

const TOKEN = 'PASTE_TOKEN_HERE';

function doPost(e) {
  const req = JSON.parse(e.postData.contents);
  if (req.token !== TOKEN) {
    return ContentService.createTextOutput('forbidden');
  }
  const lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    const ss = SpreadsheetApp.getActiveSpreadsheet();
    let sheet = ss.getSheetByName(req.sheet);
    if (!sheet) {
      sheet = ss.insertSheet(req.sheet);
    }
    if (sheet.getLastRow() === 0) {
      sheet.appendRow(req.header);
      sheet.setFrozenRows(1);
      sheet.getRange(1, 1, 1, req.header.length).setFontWeight('bold');
    }
    const row = req.row.map(function (v) {
      if (v !== null && typeof v === 'object' && 'epoch_ms' in v) {
        return new Date(v.epoch_ms);
      }
      return v === null ? '' : v;
    });
    sheet.appendRow(row);
    // Show timestamps with date and time in the sheet's time zone.
    if (row.length && row[0] instanceof Date) {
      sheet.getRange(sheet.getLastRow(), 1).setNumberFormat('yyyy-mm-dd hh:mm');
    }
    if (req.sheet === 'Loss events' && row[1] instanceof Date) {
      sheet.getRange(sheet.getLastRow(), 2).setNumberFormat('yyyy-mm-dd hh:mm');
    }
  } finally {
    lock.releaseLock();
  }
  return ContentService.createTextOutput('ok');
}
