// Pockets PK: sends new bank emails to the app. Runs every minute.
// The function name is unchanged, so the existing trigger keeps working.

const APP_URL = 'https://pockets-pk.onrender.com/email';
const SENDERS = [
  'no-reply@meezanbank.com',
  'alerts.pk@sc.com',
  'alhabib.digital@bankalhabib.com',
  'info@bankalhabib.com',
  'mcblive@mcb.com.pk',
  'debitcard.alert@mcb.com.pk',
  'e.statement@telenorbank.pk',
  'ep.notifications@telenorbank.pk',
  'ep.notifications@easypaisa.com.pk',
  'digital.banking@hbl.com',
];
const OVERLAP_SECONDS = 15 * 60; // look back a little; the app ignores repeats

function checkMCBEmails() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) return; // the previous run is still busy
  try {
    const props = PropertiesService.getScriptProperties();
    const now = Math.floor(Date.now() / 1000);
    const last = Number(props.getProperty('lastCheck')) || now;
    sendSince(last - OVERLAP_SECONDS, false);
    // Only reached if everything was delivered. Otherwise the next run tries again.
    props.setProperty('lastCheck', String(now));
  } finally {
    lock.releaseLock();
  }
}

// Run once by hand to bring in this month's payments. Sends no notifications.
function importThisMonth() {
  sendSince(Math.floor(new Date('2026-12-25T00:00:00+05:00').getTime() / 1000), true);
}

function sendSince(since, quiet) {
  const query = 'from:(' + SENDERS.join(' OR ') + ') -subject:login after:' + since;
  const messages = [];
  for (let start = 0; ; start += 50) {
    const threads = GmailApp.search(query, start, 50);
    threads.forEach(t => t.getMessages().forEach(m => {
      const from = m.getFrom().toLowerCase();
      if (m.getDate().getTime() / 1000 >= since && SENDERS.some(s => from.includes(s))) messages.push(m);
    }));
    if (threads.length < 50) break;
  }
  messages.sort((a, b) => a.getDate() - b.getDate());
  messages.forEach(m => {
    const res = UrlFetchApp.fetch(APP_URL, {
      method: 'post',
      contentType: 'application/json',
      payload: JSON.stringify({
        id: m.getId(),
        sender: m.getFrom(),
        subject: m.getSubject(),
        date: m.getDate().toISOString(),
        body: m.getBody(),
        quiet: quiet,
      }),
      muteHttpExceptions: true,
    });
    if (res.getResponseCode() !== 200) throw new Error('App answered ' + res.getResponseCode());
  });
}
