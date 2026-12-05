// Общая логика календаря. Подключается и на сайте (index.html), и на странице управления (admin.html),
// чтобы обе всегда одинаково понимали расписание. Руками этот файл менять не нужно.
(function (global) {
  'use strict';

  var TZ = 'Europe/Moscow';
  var DAY = 86400000;
  var HOUR = 3600000;
  var DOW = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'];
  var DOW_FULL = ['понедельник', 'вторник', 'среда', 'четверг', 'пятница', 'суббота', 'воскресенье'];
  var MONTHS = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря'];
  var WEEK_KEYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];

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

  // Номер дня недели (0 — Пн) по ключу 'ГГГГ-ММ-ДД'
  function dayIndexOf(key) { return (new Date(key + 'T00:00:00Z').getUTCDay() + 6) % 7; }

  function isValid(cfg) { return !!cfg && +cfg.dayEnd > +cfg.dayStart; }

  // Свободные часы дня (номера часов, с которых начинается свободный слот).
  // Если на дату есть запись в cfg.days — берём её, иначе — обычное расписание недели cfg.week.
  function freeHours(cfg, key, dayIndex) {
    var start = +cfg.dayStart, end = +cfg.dayEnd;
    var out = [], seen = {};
    function add(h) {
      if (h === Math.floor(h) && h >= start && h < end && !seen[h]) { seen[h] = true; out.push(h); }
    }
    var days = cfg.days || {};
    if (Object.prototype.hasOwnProperty.call(days, key)) {
      (Array.isArray(days[key]) ? days[key] : []).forEach(function (h) { add(+h); });
    } else {
      var r = (cfg.week || {})[WEEK_KEYS[dayIndex]];
      if (r) { for (var h = Math.ceil(+r[0]); h + 1 <= +r[1]; h++) add(h); }
    }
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
    DAY: DAY, HOUR: HOUR, DOW: DOW, DOW_FULL: DOW_FULL, MONTHS: MONTHS, WEEK_KEYS: WEEK_KEYS,
    pad: pad, hourLabel: hourLabel, mskNow: mskNow, todayStart: todayStart, weekStart: weekStart,
    dateKey: dateKey, dayIndexOf: dayIndexOf, isValid: isValid, freeHours: freeHours, runs: runs,
    rangeLabel: rangeLabel
  };
})(window);
