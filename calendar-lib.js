// Логика календаря. Подключается на сайте (index.html). Руками этот файл менять не нужно:
// расписание задаётся в schedule.txt.
(function (global) {
  'use strict';

  var TZ = 'Europe/Moscow';
  var DAY = 86400000;
  var HOUR = 3600000;
  var DOW = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'];
  var DOW_FULL = ['понедельник', 'вторник', 'среда', 'четверг', 'пятница', 'суббота', 'воскресенье'];
  var MONTHS = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря'];
  // Как можно называть день недели в schedule.txt: пн / понедельник и т.д.
  var WEEK_NAMES = [/^(пн|пон\S*)$/, /^(вт|вто\S*)$/, /^(ср|сре\S*)$/, /^(чт|чет\S*)$/, /^(пт|пят\S*)$/, /^(сб|суб\S*)$/, /^(вс|вос\S*)$/];

  function pad(n) { return n < 10 ? '0' + n : '' + n; }

  // 18 -> «18:00», в короткой записи (для узких экранов) -> «18»
  function hourLabel(h, short) { return short ? String(h) : pad(h) + ':00'; }

  // «Сейчас» по Москве, записанное как UTC-момент: вся календарная арифметика
  // не зависит от часового пояса посетителя и переходов на летнее время.
  function mskNow() {
    var p = {};
    new Intl.DateTimeFormat('en-GB', {
      timeZone: TZ, year: 'numeric', month: 'numeric', day: 'numeric',
      hour: 'numeric', minute: 'numeric', hourCycle: 'h23'
    }).formatToParts(new Date()).forEach(function (x) { p[x.type] = x.value; });
    return Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour % 24, +p.minute);
  }

  function todayStart(now) {
    var t = new Date(now);
    return Date.UTC(t.getUTCFullYear(), t.getUTCMonth(), t.getUTCDate());
  }

  // Понедельник недели со сдвигом offset (0 — текущая неделя)
  function weekStart(now, offset) {
    var t = new Date(now);
    return todayStart(now) - ((t.getUTCDay() + 6) % 7) * DAY + (offset || 0) * 7 * DAY;
  }

  // 'ГГГГ-ММ-ДД' для начала дня, заданного как UTC-момент
  function dateKey(dayMs) { return new Date(dayMs).toISOString().slice(0, 10); }

  // ---------- Чтение schedule.txt ----------

  // «10-13, 15-17» -> { ranges: [[10,13],[15,17]], all: false, bad: [] }; «весь день» -> all: true
  function parseRanges(text) {
    var res = { ranges: [], all: false, bad: [] };
    text.split(/[,;]/).forEach(function (tok) {
      tok = tok.trim();
      if (!tok) return;
      if (/^весь\s+день$/.test(tok)) { res.all = true; return; }
      var m = tok.match(/^(\d{1,2})(?::(\d{2}))?\s*[-–—]\s*(\d{1,2})(?::(\d{2}))?$/);
      // слоты целочасовые: «15:30» не поддерживается
      if (!m || (m[2] && m[2] !== '00') || (m[4] && m[4] !== '00')) { res.bad.push(tok); return; }
      var a = +m[1], b = +m[3];
      if (!(a < b && b <= 24)) { res.bad.push(tok); return; }
      res.ranges.push([a, b]);
    });
    return res;
  }

  // Правая часть строки: «занят», «занят 15-16», «свободно 12-14» или просто «10-13, 15-18»
  function parseValue(value) {
    var v = value.trim().toLowerCase(), mode = 'only', m;
    if ((m = v.match(/^(?:занят\S*|закрыт\S*|нет|выходной)\s*(.*)$/))) { mode = 'busy'; v = m[1]; }
    else if ((m = v.match(/^(?:свободн\S*|открыт\S*)\s*(.*)$/))) { mode = 'extra'; v = m[1]; }
    else if (/^[-–—]$/.test(v)) { mode = 'busy'; v = ''; }
    var r = parseRanges(v);
    r.mode = mode;
    // «свободно» без часов — весь день свободен
    if (mode === 'extra' && !r.ranges.length && !r.all && !r.bad.length) r.all = true;
    return r;
  }

  // 'ГГГГ-М-Д' или 'Д.М.ГГГГ' -> 'ГГГГ-ММ-ДД' (или null, если это не дата)
  function normalizeDate(s) {
    var m = s.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/), y, mo, d;
    if (m) { y = +m[1]; mo = +m[2]; d = +m[3]; }
    else if ((m = s.match(/^(\d{1,2})\.(\d{1,2})\.(\d{4})$/))) { d = +m[1]; mo = +m[2]; y = +m[3]; }
    else return null;
    var t = new Date(Date.UTC(y, mo - 1, d));
    if (t.getUTCFullYear() !== y || t.getUTCMonth() !== mo - 1 || t.getUTCDate() !== d) return null;
    return y + '-' + pad(mo) + '-' + pad(d);
  }

  // Читает весь файл. Непонятные строки не ломают остальное — они попадают в cfg.warnings.
  function parseSchedule(text) {
    var cfg = { dayStart: 10, dayEnd: 21, week: [null, null, null, null, null, null, null], days: {}, warnings: [] };
    String(text).replace(/^﻿/, '').split(/\r?\n/).forEach(function (raw, i) {
      var line = raw.split('#')[0].trim();
      if (!line) return;
      function warn(why) { cfg.warnings.push('Строка ' + (i + 1) + ': ' + why + ' — «' + raw.trim() + '»'); }
      var c = line.indexOf(':');
      if (c < 1) return warn('не понял (нет двоеточия)');
      var key = line.slice(0, c).trim().toLowerCase(), value = line.slice(c + 1);

      if (key === 'день') {
        var r = parseRanges(value);
        if (r.ranges.length === 1 && !r.bad.length && !r.all) { cfg.dayStart = r.ranges[0][0]; cfg.dayEnd = r.ranges[0][1]; }
        else warn('рамки дня нужно писать так: день: 10-21');
        return;
      }

      var dayIdx = -1;
      WEEK_NAMES.forEach(function (re, n) { if (re.test(key)) dayIdx = n; });
      if (dayIdx >= 0) {
        var w = parseValue(value);
        if (w.bad.length) return warn('не понял «' + w.bad.join(', ') + '» (пишите часы так: 18-21)');
        if (w.mode === 'busy' && (w.ranges.length || w.all)) return warn('для дня недели пишите свободные часы (пн: 18-21) или просто «занят»');
        cfg.week[dayIdx] = w;
        return;
      }

      var date = normalizeDate(key);
      if (date) {
        var o = parseValue(value);
        if (o.bad.length) return warn('не понял «' + o.bad.join(', ') + '» (пишите часы так: 15-16, целыми часами)');
        cfg.days[date] = o;
        return;
      }
      warn('не понял, что это: «' + key + '» (ожидается день недели, «день» или дата ГГГГ-ММ-ДД)');
    });
    return cfg;
  }

  function isValid(cfg) { return !!cfg && cfg.dayEnd > cfg.dayStart; }

  function hoursOf(spec, cfg) {
    var set = {}, h;
    if (!spec) return set;
    if (spec.all) for (h = cfg.dayStart; h < cfg.dayEnd; h++) set[h] = true;
    spec.ranges.forEach(function (r) { for (h = r[0]; h < r[1]; h++) set[h] = true; });
    return set;
  }

  // Свободные часы дня (номера часов, с которых начинается свободный слот):
  // обычные часы дня недели, а если на эту дату есть исключение — с поправкой на него.
  function freeHours(cfg, key, dayIndex) {
    var set = hoursOf(cfg.week[dayIndex], cfg);
    var o = cfg.days[key];
    if (o) {
      var oh = hoursOf(o, cfg), h;
      if (o.mode === 'only') set = oh;
      else if (o.mode === 'extra') { for (h in oh) set[h] = true; }
      else if (!o.ranges.length && !o.all) set = {};          // «занят» — весь день
      else { for (h in oh) delete set[h]; }                    // «занят 15-16» — убрать эти часы
    }
    var out = [];
    for (var k in set) { var n = +k; if (n >= cfg.dayStart && n < cfg.dayEnd) out.push(n); }
    return out.sort(function (a, b) { return a - b; });
  }

  // Подряд идущие свободные часы -> интервалы [с, до): [10, 11, 12, 15] -> [[10, 13], [15, 16]]
  function runs(hours) {
    var out = [];
    hours.forEach(function (h) {
      var last = out[out.length - 1];
      if (last && last[1] === h) last[1] = h + 1; else out.push([h, h + 1]);
    });
    return out;
  }

  // Подпись недели. Год показываем, только если неделя не целиком в текущем году.
  // Внутри «6 декабря» пробел неразрывный, чтобы на узком экране строка переносилась только по тире.
  function rangeLabel(first, last, currentYear) {
    var NB = ' ';
    var a = new Date(first), b = new Date(last);
    var sameYear = a.getUTCFullYear() === b.getUTCFullYear();
    var showYear = !sameYear || b.getUTCFullYear() !== currentYear;
    function part(d) {
      return d.getUTCDate() + NB + MONTHS[d.getUTCMonth()] + (showYear ? NB + d.getUTCFullYear() : '');
    }
    if (!sameYear || a.getUTCMonth() !== b.getUTCMonth()) return part(a) + ' – ' + part(b);
    return a.getUTCDate() + '–' + part(b);
  }

  global.CalLib = {
    DAY: DAY, HOUR: HOUR, DOW: DOW, DOW_FULL: DOW_FULL, MONTHS: MONTHS,
    pad: pad, hourLabel: hourLabel, mskNow: mskNow, todayStart: todayStart, weekStart: weekStart,
    dateKey: dateKey, parseSchedule: parseSchedule, isValid: isValid, freeHours: freeHours, runs: runs,
    rangeLabel: rangeLabel
  };
})(window);
