/**
 * DAWAM website contact form -> Google Sheet.
 *
 * Setup (once, in the maintainer's Google account):
 * 1. Create a Google Sheet. Open Extensions > Apps Script, replace the code with this file, and save.
 * 2. Deploy > New deployment > Select type: Web app.
 *    Execute as: Me. Who has access: Anyone. Click Deploy and allow the permissions.
 * 3. Copy the Web app URL (it ends in /exec) into data-endpoint on <form id="cform"> in site/index.html.
 *
 * After editing this script, use Deploy > Manage deployments > Edit > New version, so the URL stays the same.
 */

const SHEET_NAME = 'Messages';
const NOTIFY_BY_EMAIL = true; // sends each message to the account that owns the script

function doPost(e) {
  const p = (e && e.parameter) || {};
  if (p.website) return done_(); // hidden field: only bots fill it in

  const name = clean_(p.name, 200);
  const email = clean_(p.email, 320);
  const message = clean_(p.message, 4000);
  if (!name || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email) || message.length < 10) return done_();

  const row = [new Date(), name, email, clean_(p.company, 200), clean_(p.topic, 50), message, clean_(p.page, 300)];

  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    const book = SpreadsheetApp.getActiveSpreadsheet();
    const sheet = book.getSheetByName(SHEET_NAME) || book.insertSheet(SHEET_NAME);
    if (sheet.getLastRow() === 0) {
      sheet.appendRow(['Received', 'Name', 'Email', 'Company', 'Topic', 'Message', 'Page']);
      sheet.setFrozenRows(1);
    }
    sheet.appendRow(row);
  } finally {
    lock.releaseLock();
  }

  if (NOTIFY_BY_EMAIL) {
    MailApp.sendEmail({
      to: Session.getEffectiveUser().getEmail(),
      replyTo: email,
      subject: 'DAWAM website: ' + (row[4] || 'Message') + ' from ' + name,
      body: message + '\n\n' + name + ' <' + email + '>' + (row[3] ? '\n' + row[3] : ''),
    });
  }
  return done_();
}

// Trim, cap the length, and stop the Sheet from reading text as a formula.
function clean_(value, max) {
  const text = String(value || '').trim().slice(0, max);
  return /^[=+\-@]/.test(text) ? "'" + text : text;
}

function done_() {
  return ContentService.createTextOutput('ok');
}
