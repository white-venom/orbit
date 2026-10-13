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
 * Tested with MeshCentral 1.2.6, whose guest page has connectDesktop(e, contype, tsid, consent) and sets
 * desktop.options.tsid. When the page doesn't look like that (another version), nothing is changed and a badge says
 * the console is shown. Orbit's backend also checks MeshCentral's version before it offers a session.
 *
 * It does nothing on other pages, without tsid, or for Intel AMT (hardware) desktops. Plain ES5, no dependencies.
 * Tests: frontend/src/lib/meshcentral-addon.test.ts.
 */
(function () {
  'use strict';
  if (!/\/sharing$/.test(window.location.pathname)) { return; }
  var match = /[?&]tsid=(\d{1,5})(?:&|$)/.exec(window.location.search);
  if (!match) { return; }
  var tsid = parseInt(match[1], 10);
  if (isNaN(tsid) || tsid > 65535) { return; }

  /** MeshCentral 1.2.6's guest page: connectDesktop(e, contype, tsid, consent) that passes tsid on as options.tsid
   *  (property names survive the page's minifier). */
  function looksTested(fn) {
    if (typeof fn !== 'function' || fn.length < 3) { return false; }
    var source = '';
    try { source = String(fn); } catch (ex) { return false; }
    return /\.tsid\b/.test(source);
  }

  function hook() {
    var original = window.connectDesktop;
    if (typeof original === 'function' && original.orbitSession === true) { return true; }
    if (!looksTested(original)) { return false; }
    var wrapped = function (e, contype, sessionId, consent) {
      // contype 2 = Intel AMT hardware desktop (no Windows sessions); 0 / null / 1 / 3 = the agent's desktop.
      if (contype !== 2 && (sessionId === undefined || sessionId === null)) { sessionId = tsid; }
      return original.call(this, e, contype, sessionId, consent);
    };
    wrapped.orbitSession = true;
    window.connectDesktop = wrapped;
    return true;
  }

  function badge(text, warn) {
    if (!document.body || document.getElementById('orbitSessionBadge')) { return; }
    var b = document.createElement('div');
    b.id = 'orbitSessionBadge';
    b.setAttribute('role', 'status');
    b.textContent = text;
    b.style.cssText = 'position:fixed;right:8px;bottom:8px;z-index:1000;padding:4px 8px;border-radius:4px;' +
      'color:#fff;font:12px sans-serif;pointer-events:none;background:' + (warn ? 'rgba(180,83,9,0.92)' : 'rgba(0,0,0,0.7)');
    document.body.appendChild(b);
  }

  function ready() {
    if (hook()) {
      badge('Orbit asked for Windows session ' + tsid, false);
    } else {
      badge("Orbit couldn't ask for Windows session " + tsid + ' on this MeshCentral version: this is the console', true);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', ready);
  } else {
    ready();
  }
})();
