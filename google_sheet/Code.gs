/**
 * Paper-trading log for intraday-rulebook. Paste into Extensions > Apps Script of a
 * Google Sheet, set the SECRET script property, and deploy as a web app (see README.md).
 * Each POST carries one day of one strategy: its row in "Daily" and its trades in
 * "Trades" are replaced, so re-sending a date never creates duplicates.
 */
var DAILY = ['date', 'status', 'bias', 'watchlist', 'trades', 'wins', 'losses', 'gross_pnl', 'costs',
  'net_pnl', 'r_total', 'open_at_end', 'daily_limit_hit', 'total_trades', 'total_net_pnl',
  'win_rate_pct', 'expectancy_rs', 'note', 'updated', 'strategy'];
var DAILY_HEAD = ['Date', 'Status', 'Bias', 'Watchlist', 'Trades', 'Wins', 'Losses', 'Gross ₹', 'Costs ₹',
  'Net ₹', 'Total R', 'Open at end', 'Daily limit hit', 'All trades so far', 'Net ₹ so far',
  'Win rate % so far', 'Expectancy ₹/trade', 'Note', 'Updated', 'Strategy'];
var TRADES = ['date', 'symbol', 'side', 'score', 'entry_time', 'entry', 'initial_stop', 'qty', 'exit_time',
  'avg_exit', 'exit_reason', 't1_hit', 'gross_pnl', 'costs', 'net_pnl', 'r_multiple', 'notes', 'strategy'];
var TRADES_HEAD = ['Date', 'Symbol', 'Side', 'Score', 'Entry time', 'Entry', 'Stop', 'Qty', 'Exit time',
  'Avg exit', 'Exit reason', 'T1 hit', 'Gross ₹', 'Costs ₹', 'Net ₹', 'R', 'Notes', 'Strategy'];

function doPost(e) {
  var lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    var body = JSON.parse(e.postData.contents);
    var secret = PropertiesService.getScriptProperties().getProperty('SECRET');
    if (!secret || body.secret !== secret) return reply({ok: false, error: 'bad secret'});
    var day = body.day, date = String(day.date), strat = String(day.strategy || 'orb');
    var ss = SpreadsheetApp.getActiveSpreadsheet();

    var d = sheet(ss, 'Daily', DAILY_HEAD);
    var old = findRow(d, date, strat);          // a backfill lists columns it doesn't know in body.keep
    if (old) (body.keep || []).forEach(function (k) { day[k] = old[DAILY.indexOf(k)]; });
    removeRows(d, date, strat, DAILY.length);
    d.appendRow(DAILY.map(function (k) { return day[k] === undefined ? '' : day[k]; }));
    sortByDate(d, DAILY.length);
    recolour(d, DAILY.length, DAILY.indexOf('net_pnl'));

    var t = sheet(ss, 'Trades', TRADES_HEAD);
    removeRows(t, date, strat, TRADES.length);
    (body.trades || []).forEach(function (r) {
      t.appendRow(TRADES.map(function (k) { return r[k] === undefined ? '' : r[k]; }));
    });
    sortByDate(t, TRADES.length);
    return reply({ok: true, date: date, trades: (body.trades || []).length});
  } catch (err) {
    return reply({ok: false, error: String(err)});
  } finally {
    lock.releaseLock();
  }
}

function sheet(ss, name, head) {
  var s = ss.getSheetByName(name) || ss.insertSheet(name);
  if (s.getLastRow() === 0) {
    s.appendRow(head);
    s.getRange(1, 1, 1, head.length).setFontWeight('bold').setBackground('#eef1f5');
    s.setFrozenRows(1);
    s.getRange('A:A').setNumberFormat('@');
  } else if (s.getRange(1, head.length).getValue() === '') {   // sheet from before the Strategy column
    s.getRange(1, head.length).setValue(head[head.length - 1]).setFontWeight('bold').setBackground('#eef1f5');
  }
  return s;
}

// Row numbers for this date and strategy (the last column; blank in old rows = orb), bottom up.
function rowsFor(s, date, strat, cols) {
  var n = s.getLastRow(), out = [];
  if (n < 2) return out;
  var v = s.getRange(2, 1, n - 1, cols).getDisplayValues();
  for (var i = v.length - 1; i >= 0; i--)
    if (v[i][0] === date && (v[i][cols - 1] || 'orb') === strat) out.push(i + 2);
  return out;
}

function findRow(s, date, strat) {       // that day's values in "Daily", or null
  var rows = rowsFor(s, date, strat, DAILY.length);
  return rows.length ? s.getRange(rows[0], 1, 1, DAILY.length).getValues()[0] : null;
}

function removeRows(s, date, strat, cols) {
  rowsFor(s, date, strat, cols).forEach(function (i) { s.deleteRow(i); });
}

function sortByDate(s, cols) {
  if (s.getLastRow() > 2) s.getRange(2, 1, s.getLastRow() - 1, cols).sort({column: 1, ascending: true});
}

function recolour(s, cols, pnlIdx) {     // green day, red day, plain day
  var n = s.getLastRow();
  if (n < 2) return;
  var pnl = s.getRange(2, pnlIdx + 1, n - 1, 1).getValues();
  s.getRange(2, 1, n - 1, cols).setBackgrounds(pnl.map(function (r) {
    var c = r[0] > 0 ? '#e6f4ea' : r[0] < 0 ? '#fce8e6' : null;
    return Array(cols).fill(c);
  }));
}

function reply(o) {
  return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON);
}
