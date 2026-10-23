/* Orbit add-on for MeshCentral's guest page (orbit-session-picker). Mounted read-only at
 * /opt/meshcentral/meshcentral-web/public/scripts/custom.js (infra/docker-compose.yml); MeshCentral serves files there
 * instead of its own, and every page it renders loads scripts/custom.js (webserver.js getRenderArgs).
 *
 * Why: on a Windows server with several people signed in over Remote Desktop, MeshCentral's desktop shows the console
 * unless the viewer asks for a Windows session. Its agent supports that (agents/meshcore.js: an "options" control
 * message with "tsid" before the desktop starts -> getRemoteDesktopStream(tsid); the consent prompt, notice and bar
 * then show in that session too), and its full web UI offers a session list. The guest page that Orbit's remote links
 * open has no such list, so Orbit adds "tsid=<Windows session id>" to the link and this script passes it on when the
 * desktop connects. MeshCentral doesn't bind a link to a session: this only ASKS for one (Orbit's backend keeps the
 * consent at least "notify" on such machines and audits the session as requested).
 *
 * One desktop per machine: MeshCentral's desktop multiplexer runs one stream per device, started with the FIRST
 * viewer's options, and later viewers join it. Orbit tags each link's guest name with what it asked for
 * ("Orbit: Asha (session 3)" / "(console)"), and a console link on a multi-user machine carries "orbit=console". When
 * the desktop opens, MeshCentral sends every viewer the list of viewers (metadata, first viewer first). If the first
 * viewer's tag isn't what this link asked for (someone else's stream shows another screen, or this link's tsid was
 * edited), the add-on disconnects at once and says why.
 *
 * Tested with MeshCentral 1.2.6 and 1.3.0 (the same guest page), whose guest page has connectDesktop(e, contype, tsid, consent) and sets
 * desktop.options.tsid. When the page doesn't look like that (another version), nothing is changed and a badge says
 * the console is shown. Orbit's backend also checks MeshCentral's version before it offers a session.
 *
 * It does nothing on other pages, without tsid / orbit=console, or for Intel AMT (hardware) desktops. Plain ES5.
 * Tests: frontend/src/lib/meshcentral-addon.test.ts.
 */

/* Ctrl+Alt+Del button (user, 15 Oct 2026). On a remote desktop the viewer's own Windows keeps Ctrl+Alt+Del for itself,
 * so a locked remote screen can't be opened from the keyboard. MeshCentral's guest page (1.2.6, 1.3.0) can send it (sendCAD() ->
 * desktop.m.sendcad()), but only from a small key list on the second toolbar line. This puts a "Ctrl+Alt+Del" button
 * right after Disconnect, on every remote link. It shows only while the desktop is connected with control: a view-only
 * link (MeshCentral hides its key list there) gets none. */
(function () {
  'use strict';
  if (!/\/sharing$/.test(window.location.pathname)) { return; }
  var ID = 'orbitCadButton';

  function sendCad() {
    var d = window.desktop;
    if (!d || d.State !== 3) { return; }
    if (typeof window.sendCAD === 'function') { window.sendCAD(); return; }
    if (d.m && typeof d.m.sendcad === 'function') { d.m.sendcad(); }
  }

  function sync() {
    var b = document.getElementById(ID);
    if (!b) { return; }
    var keys = document.getElementById('deskkeys');
    var viewOnly = !!(keys && keys.style.display === 'none');
    var d = window.desktop;
    var connected = !!(d && d.State === 3);
    b.parentNode.style.display = connected && !viewOnly ? '' : 'none';
    b.disabled = !connected;
    // A view-only link says so, so nobody looks for the missing key buttons (user, 22 Oct 2026).
    var note = document.getElementById(ID + 'Note');
    if (note) { note.style.display = connected && viewOnly ? '' : 'none'; }
  }

  function add() {
    if (document.getElementById(ID)) { return true; }
    var anchor = document.getElementById('disconnectbutton1span');
    if (!anchor || !anchor.parentNode) { return false; }
    var span = document.createElement('span');
    span.id = ID + 'Span';
    span.appendChild(document.createTextNode(' '));
    var b = document.createElement('input');
    b.type = 'button';
    b.id = ID;
    b.value = 'Ctrl+Alt+Del';
    b.title = 'Send Ctrl+Alt+Del to the remote computer (your own keyboard can\'t: your Windows keeps it)';
    b.onclick = sendCad;
    b.onkeypress = function () { return false; };
    b.onkeydown = function () { return false; };
    span.appendChild(b);
    anchor.parentNode.insertBefore(span, anchor.nextSibling);
    var note = document.createElement('span');
    note.id = ID + 'Note';
    note.textContent = ' View only: keyboard and key buttons (Ctrl+Alt+Del) are off. For control, open Remote > Desktop.';
    note.style.cssText = 'margin-left:8px;font-size:12px;color:#555';
    note.style.display = 'none';
    anchor.parentNode.insertBefore(note, span.nextSibling);
    // MeshCentral redraws its buttons in updateDesktopButtons(); follow it, and check once a second as a fallback.
    var original = window.updateDesktopButtons;
    if (typeof original === 'function' && original.orbitCad !== true) {
      var wrapped = function () { var r = original.apply(this, arguments); sync(); return r; };
      wrapped.orbitCad = true;
      window.updateDesktopButtons = wrapped;
    }
    sync();
    window.setInterval(sync, 1000);
    return true;
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', add);
  } else {
    add();
  }
})();

(function () {
  'use strict';
  if (!/\/sharing$/.test(window.location.pathname)) { return; }
  var query = window.location.search;
  var wanted = null; // what this link asked for: a Windows session id, or 'console'
  var match = /[?&]tsid=(\d{1,5})(?:&|$)/.exec(query);
  if (match) {
    wanted = parseInt(match[1], 10);
    if (isNaN(wanted) || wanted > 65535) { return; }
  } else if (/[?&]orbit=console(?:&|$)/.test(query)) {
    wanted = 'console';
  } else {
    return;
  }
  var tsid = typeof wanted === 'number' ? wanted : null;

  function label(target) {
    if (target === 'console') { return 'the console'; }
    if (typeof target === 'number') { return 'Windows session ' + target; }
    return "a screen Orbit can't name";
  }

  /** What a viewer key asked for ("<user id>/guest:<base64 guest name>", Orbit's tag at the end), null = can't tell. */
  function tagOf(key) {
    var i = String(key).indexOf('/guest:');
    if (i < 0) { return null; }
    var name = '';
    try { name = window.atob(String(key).substring(i + 7)); } catch (ex) { return null; }
    var m = /\((console|session (\d{1,5}))\)\s*$/.exec(name);
    if (!m) { return null; }
    return m[1] === 'console' ? 'console' : parseInt(m[2], 10);
  }

  /** MeshCentral 1.2.6's guest page (unchanged in 1.3.0): connectDesktop(e, contype, tsid, consent) that passes tsid on as options.tsid
   *  (property names survive the page's minifier). */
  function looksTested(fn) {
    if (typeof fn !== 'function' || fn.length < 3) { return false; }
    var source = '';
    try { source = String(fn); } catch (ex) { return false; }
    return /\.tsid\b/.test(source);
  }

  function badge(text, warn) {
    if (!document.body) { return; }
    var b = document.getElementById('orbitSessionBadge');
    if (!b) {
      b = document.createElement('div');
      b.id = 'orbitSessionBadge';
      b.setAttribute('role', 'status');
      document.body.appendChild(b);
    }
    b.textContent = text;
    b.style.cssText = 'position:fixed;right:8px;bottom:8px;z-index:1000;padding:4px 8px;border-radius:4px;max-width:90%;' +
      'color:#fff;font:12px sans-serif;pointer-events:none;background:' + (warn ? 'rgba(180,83,9,0.92)' : 'rgba(0,0,0,0.7)');
  }

  /** Once per connection: the first metadata names the viewers, the first one being whoever started the stream. */
  function watch(original) {
    var d = window.desktop;
    if (!d || typeof d !== 'object' || d.orbitWatched === true) { return; }
    d.orbitWatched = true;
    var previous = d.onMetadataChange;
    var checked = false;
    d.onMetadataChange = function (metadata) {
      if (!checked && metadata && metadata.users && typeof metadata.users === 'object') {
        checked = true;
        var keys = Object.keys(metadata.users);
        var shows = keys.length > 0 ? tagOf(keys[0]) : wanted;
        if (shows !== wanted) {
          try { if (window.desktop === d) { original.call(window, null, 0); } } catch (ex) { }
          badge('Orbit stopped this desktop: it would show ' + label(shows) + ', but this link asked for ' + label(wanted) +
            '. Someone may already be viewing that screen: try again when they have closed it.', true);
          return;
        }
      }
      if (typeof previous === 'function') { return previous.apply(this, arguments); }
    };
  }

  function hook() {
    var original = window.connectDesktop;
    if (typeof original === 'function' && original.orbitSession === true) { return true; }
    if (!looksTested(original)) { return false; }
    var wrapped = function (e, contype, sessionId, consent) {
      // contype 2 = Intel AMT hardware desktop (no Windows sessions); 0 / null / 1 / 3 = the agent's desktop.
      if (contype === 2) { return original.call(this, e, contype, sessionId, consent); }
      if (tsid !== null && (sessionId === undefined || sessionId === null)) { sessionId = tsid; }
      var result = original.call(this, e, contype, sessionId, consent);
      if (contype !== 0) { watch(original); }
      return result;
    };
    wrapped.orbitSession = true;
    window.connectDesktop = wrapped;
    return true;
  }

  function ready() {
    if (hook()) {
      badge('Orbit asked for ' + label(wanted), false);
    } else if (tsid !== null) {
      badge("Orbit couldn't ask for Windows session " + tsid + ' on this MeshCentral version: this is the console', true);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', ready);
  } else {
    ready();
  }
})();
