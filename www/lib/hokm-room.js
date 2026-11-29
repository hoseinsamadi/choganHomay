/* Optional LAN rooms for Hokm. The Python host keeps the authoritative game state. */
(function (global) {
  'use strict';
  global.ChoganHokmRoom = {
    card: function (C, card, classes) {
      var node = C.cards.el(card, classes);
      if (C.state.settings.lang !== 'fa') return node;
      var rank = C.cards.rank(card);
      var names = {0: 'تک', 10: 'سرباز', 11: 'ملکه', 12: 'شاه'};
      var title = names[rank] || C.num(rank + 1);
      var suit = ['گشنیز', 'خشت', 'دل', 'پیک'][C.cards.suit(card)];
      node.querySelector('.ch-pcard__r').textContent = title;
      node.setAttribute('aria-label', title + ' ' + suit);
      node.title = title + ' ' + suit;
      return node;
    },
    attach: function (o) {
      var C = o.C, ctx = o.ctx, gameWrap = o.gameWrap, root = C.el('div', { class: 'hk-room', hidden: '' });
      var room = null, token = '', code = '', inviteUrl = '', timer = null, busy = false, lastPaint = '';
      var profileName = (C.state.profile && C.state.profile.name) || '';
      var word = function (fa, en) { return (document.documentElement.lang || 'fa').slice(0, 2) === 'fa' ? fa : en; };
      var labels = {
        rooms: word('تالار حکم', 'Hokm room'), name: word('نام بازیکن', 'Player name'), create: word('ساخت تالار', 'Create room'),
        join: word('پیوستن به تالار', 'Join room'), code: word('کد تالار', 'Room code'), back: word('بازگشت به بازی', 'Back to game'),
        wait: word('منتظر بازیکنان هستیم', 'Waiting for players'), start: word('شروع بازی', 'Start game'),
        seats: word('بازیکنان', 'Players'), empty: word('منتظر بازیکن…', 'Waiting for player…'), online: word('وصل', 'Online'), offline: word('قطع', 'Offline'),
        scan: word('برای پیوستن، این کد را با دوربین گوشی اسکن کن.', 'Scan this code with a phone camera to join.'),
        codeLabel: word('کد چهارحرفی تالار', 'Four-character room code'), turn: word('نوبت', 'Turn'),
        choose: word('حاکم خال حکم را انتخاب می‌کند.', 'The hakem chooses trump.'),
        next: word('دست بعد', 'Next hand'), done: word('بازی تمام شد', 'Game over'),
        error: word('سرور تالار در دسترس نیست؛ سرور محلی چوگان را اجرا کن.', 'Room server unavailable. Start the Chogan LAN server.'),
        copy: word('کپی پیوند', 'Copy invite link'), leave: word('خروج از تالار', 'Leave room'), needName: word('اول یک نام کوتاه بنویس.', 'Enter a nickname first.'),
        score: word('امتیاز', 'Score'), tricks: word('دست', 'Tricks'), playing: word('در حال بازی', 'Playing')
      };
      function button(text, fn, quiet) {
        var b = C.el('button', { class: 'hk-room-button' + (quiet ? ' hk-room-button--quiet' : ''), type: 'button', text: text });
        b.addEventListener('click', fn); return b;
      }
      function cardNode(card, legal, fn) {
        var b = global.ChoganHokmRoom.card(C, card, 'hk-room-cardface');
        b.disabled = !legal;
        if (legal) b.addEventListener('click', fn);
        return b;
      }
      function api(url, body) {
        return fetch(url, body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : { cache: 'no-store' })
          .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || 'Request failed'); return j; }); });
      }
      function saveToken() { try { sessionStorage.setItem('chogan.hokm.room.' + code, token); } catch (_) {} }
      function clearToken() { try { sessionStorage.removeItem('chogan.hokm.room.' + code); } catch (_) {} }
      function nameValue() { var e = root.querySelector('[name=player-name]'); return (e ? e.value : profileName).trim().slice(0, 20); }
      function showError(message) {
        var status = root.querySelector('.hk-room-status');
        if (status) status.textContent = message || labels.error;
      }
      function open(invite) {
        stopPoll();
        gameWrap.hidden = true; root.hidden = false;
        if (!root.parentNode) ctx.main.appendChild(root);
        code = (invite || '').toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 4);
        token = '';
        if (code) { try { token = sessionStorage.getItem('chogan.hokm.room.' + code) || ''; } catch (_) {} }
        if (code && token) joinRoom(code, token);
        else if (code) invitePrompt(code);
        else welcome();
      }
      function closeRoom() {
        stopPoll();
        var payload = code && token ? api('/api/room', { action: 'leave', code: code, token: token }).catch(function () {}) : Promise.resolve();
        payload.then(function () { clearToken(); room = null; token = ''; code = ''; root.hidden = true; gameWrap.hidden = false; });
      }
      function stopPoll() { if (timer) { clearTimeout(timer); timer = null; } }
      function poll() {
        if (!code || !token || root.hidden) return;
        api('/api/room?code=' + encodeURIComponent(code) + '&token=' + encodeURIComponent(token))
          .then(function (r) { receive(r); })
          .catch(function (e) { showError(e.message || labels.error); })
          .finally(function () { if (!root.hidden) timer = setTimeout(poll, document.hidden ? 3500 : 1200); });
      }
      function receive(r) {
        room = r;
        var stamp = JSON.stringify([r.version, r.status, r.players.map(function (p) { return [p.name, p.online]; }), r.game]);
        if (stamp !== lastPaint) { lastPaint = stamp; renderRoom(); }
      }
      function post(action, extra) {
        if (busy) return;
        busy = true;
        var body = Object.assign({ action: action, code: code, token: token }, extra || {});
        api('/api/room', body).then(function (r) {
          if (r.room) receive(r.room);
          if (action === 'leave') closeRoom();
        }).catch(function (e) { showError(e.message); }).finally(function () { busy = false; });
      }
      function welcome() {
        stopPoll(); room = null; lastPaint = ''; inviteUrl = ''; root.innerHTML = '';
        var panel = C.el('section', { class: 'hk-room-card' });
        panel.appendChild(C.el('h2', { text: labels.rooms }));
        var name = C.el('input', { class: 'hk-room-input', name: 'player-name', maxlength: '20', autocomplete: 'nickname', placeholder: labels.name, value: profileName });
        panel.appendChild(name);
        var actions = C.el('div', { class: 'hk-room-actions' });
        actions.appendChild(button(labels.create, createRoom));
        var codeInput = C.el('input', { class: 'hk-room-input', name: 'room-code', maxlength: '4', placeholder: labels.codeLabel, autocapitalize: 'characters', dir: 'ltr' });
        actions.appendChild(codeInput);
        actions.appendChild(button(labels.join, function () { joinRoom(codeInput.value, ''); }, true));
        panel.appendChild(actions);
        var status = C.el('p', { class: 'hk-room-status', 'aria-live': 'polite', text: labels.error });
        panel.appendChild(status); panel.appendChild(button(labels.back, closeRoom, true));
        root.appendChild(panel);
      }
      function createRoom() {
        if (!nameValue()) { showError(labels.needName); return; }
        api('/api/room', { action: 'create', name: nameValue() }).then(function (r) {
          token = r.token; code = r.room.code; inviteUrl = r.join_url || ''; saveToken(); room = r.room; lastPaint = ''; renderRoom(); poll();
        }).catch(function (e) { showError(e.message || labels.error); });
      }
      function invitePrompt(inviteCode) {
        room = null; lastPaint = ''; root.innerHTML = '';
        var panel = C.el('section', { class: 'hk-room-card' });
        panel.appendChild(C.el('h2', { text: labels.rooms + ' · ' + inviteCode }));
        panel.appendChild(C.el('input', { class: 'hk-room-input', name: 'player-name', maxlength: '20', autocomplete: 'nickname', placeholder: labels.name, required: '' }));
        var actions = C.el('div', { class: 'hk-room-actions' });
        actions.appendChild(button(labels.join, function () { joinRoom(inviteCode, ''); }));
        actions.appendChild(button(labels.back, closeRoom, true));
        panel.appendChild(actions); panel.appendChild(C.el('p', { class: 'hk-room-status', 'aria-live': 'polite' })); root.appendChild(panel);
      }
      function joinRoom(value, oldToken) {
        var chosen = (value || '').toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 4);
        if (chosen.length !== 4) { welcome(); showError(labels.codeLabel); return; }
        if (!nameValue() && !oldToken) { showError(labels.needName); return; }
        code = chosen;
        if (!root.parentNode) ctx.main.appendChild(root);
        gameWrap.hidden = true; root.hidden = false; root.innerHTML = '';
        var panel = C.el('section', { class: 'hk-room-card' });
        panel.appendChild(C.el('h2', { text: labels.rooms + ' · ' + code }));
        var status = C.el('p', { class: 'hk-room-status', text: labels.wait, 'aria-live': 'polite' }); panel.appendChild(status); root.appendChild(panel);
        api('/api/room', { action: 'join', code: code, name: nameValue(), token: oldToken || '' }).then(function (r) {
          token = r.token; inviteUrl = r.join_url || ''; saveToken(); receive(r.room); poll();
        }).catch(function (e) { welcome(); showError(e.message || labels.error); });
      }
      function renderRoom() {
        if (!room) return;
        root.innerHTML = '';
        var panel = C.el('section', { class: 'hk-room-card' });
        var me = room.players[room.seat];
        panel.appendChild(C.el('h2', { text: labels.rooms + ' · ' + (me ? me.name : '') }));
        panel.appendChild(C.el('div', { class: 'hk-room-code', text: room.code }));
        if (room.status === 'waiting') {
          var joinUrl = inviteUrl || (location.origin + location.pathname + '?room=' + encodeURIComponent(room.code));
          var img = C.el('img', { class: 'hk-room-qr', alt: labels.scan, src: '/api/qr.svg?text=' + encodeURIComponent(joinUrl) });
          panel.appendChild(img); panel.appendChild(C.el('p', { class: 'ch-dim', text: labels.scan }));
          var players = C.el('div', { class: 'hk-room-players' });
          room.players.forEach(function (p, i) {
            var tile = C.el('div', { class: 'hk-room-player' + (p.name ? '' : ' hk-room-player--empty') });
            tile.appendChild(C.el('b', { text: p.name || (labels.empty + ' ' + C.num(i + 1)) }));
            tile.appendChild(C.el('span', { class: 'ch-badge', text: p.name ? (p.online ? labels.online : labels.offline) : C.num(i + 1) }));
            players.appendChild(tile);
          });
          panel.appendChild(players);
          var actions = C.el('div', { class: 'hk-room-actions' });
          if (room.seat === room.host) {
            var begin = button(labels.start, function () { post('start', { target: (room.settings && room.settings.target) || 3 }); }, false);
            begin.disabled = !room.players.every(function (p) { return p.name && p.online; });
            actions.appendChild(begin);
          }
          actions.appendChild(button(labels.copy, function () {
            if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(joinUrl).then(function () { C.ui.toast({ title: labels.copy }); }).catch(function () {});
            else { var tmp = C.el('textarea', { value: joinUrl, readonly: '' }); root.appendChild(tmp); tmp.select(); try { document.execCommand('copy'); } catch (_) {} tmp.remove(); }
          }, true));
          actions.appendChild(button(labels.leave, closeRoom, true)); panel.appendChild(actions);
        } else if (room.game) {
          renderGame(panel, room.game);
        }
        panel.appendChild(C.el('p', { class: 'hk-room-status', 'aria-live': 'polite', text: room.status === 'waiting' ? labels.wait : labels.playing }));
        root.appendChild(panel);
      }
      function renderGame(panel, game) {
        panel.appendChild(C.el('div', { class: 'hk-room-actions' }, [
          C.el('span', { class: 'ch-badge', text: labels.score + ' ' + C.num(game.score[0]) + ' – ' + C.num(game.score[1]) }),
          C.el('span', { class: 'ch-badge', text: labels.tricks + ' ' + C.num(game.tricks[0]) + ' – ' + C.num(game.tricks[1]) })
        ]));
        var players = C.el('div', { class: 'hk-room-table', role: 'group', 'aria-label': labels.playing });
        game.trick.forEach(function (entry) {
          players.appendChild(C.el('div', { class: 'hk-room-player' }, [C.el('small', { text: room.players[entry.seat].name }), global.ChoganHokmRoom.card(C, entry.card, '')]));
        });
        for (var i = game.trick.length; i < 4; i++) players.appendChild(C.el('div', { class: 'hk-room-player hk-room-player--empty', text: '—' }));
        panel.appendChild(players);
        if (game.phase === 'done') {
          panel.appendChild(C.el('h2', { text: labels.done + ' · ' + C.num(game.score[0]) + ' – ' + C.num(game.score[1]) }));
          panel.appendChild(button(labels.leave, closeRoom, true)); return;
        }
        if (game.phase === 'handover') {
          panel.appendChild(C.el('p', { class: 'ch-dim', text: word('این دست تمام شد. برای پخش دست بعدی آماده‌اید؟', 'The hand is over. Ready to deal the next one?') }));
          panel.appendChild(button(labels.next, function () { post('next'); })); return;
        }
        panel.appendChild(C.el('p', { class: 'hk-room-status', text: game.phase === 'trump' ? labels.choose : labels.turn + ': ' + room.players[game.turn].name }));
        if (game.phase === 'trump' && game.hakem === room.seat) {
          var suits = C.el('div', { class: 'hk-suits' });
          [0, 1, 3, 2].forEach(function (s) {
            var b = C.el('button', { class: 'hk-suit' + (s === 1 || s === 2 ? ' hk-suit--red' : ''), type: 'button', text: C.cards.GLYPH[s] });
            b.addEventListener('click', function () { post('trump', { suit: s }); }); suits.appendChild(b);
          });
          panel.appendChild(suits);
        }
        var hand = C.el('div', { class: 'hk-room-hand', role: 'group', 'aria-label': labels.playing });
        (game.hand || []).forEach(function (c) { hand.appendChild(cardNode(c, game.legal.indexOf(c) >= 0, function () { post('play', { card: c }); })); });
        panel.appendChild(hand);
      }
      return { open: open, close: closeRoom };
    }
  };
})(window);
