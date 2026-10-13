/* Orbit add-on for MeshCentral's guest page (orbit-session-picker). Mounted read-only at
 * /opt/meshcentral/meshcentral-web/public/scripts/custom.js (infra/docker-compose.yml); MeshCentral serves files there
 * instead of its own, and every page it renders loads scripts/custom.js (webserver.js getRenderArgs).
 *
 * Why: on a Windows server with several people signed in over Remote Desktop, MeshCentral's desktop shows the console
 * unless the viewer asks for a Windows session. Its agent supports that (agents/meshcore.js: an "options" control
 * message with "tsid" before the desktop starts -> getRemoteDesktopStream(tsid); the consent prompt, notice and bar
 * then show in that session too), and its full web UI offers a session list. The guest page that Orbit's remote links
 * open has no such list, so Orbit adds "tsid=<Windows session id>" to the link and this script passes it on when the
 * desktop connects. Orbit's backend checks for the marker "orbit-session-picker" before it offers a chosen session.
 *
 * It does nothing on other pages, without tsid, or for Intel AMT (hardware) desktops. Plain ES5, no dependencies.
 */
(function () {
  'use strict';
  if (!/\/sharing$/.test(window.location.pathname)) { return; }
  var match = /[?&]tsid=(\d{1,5})(?:&|$)/.exec(window.location.search);
  if (!match) { return; }
  var tsid = parseInt(match[1], 10);
  if (isNaN(tsid) || tsid > 65535) { return; }

  function hook() {
    var original = window.connectDesktop;
    if (typeof original !== 'function' || original.orbitSession === true) { return false; }
    var wrapped = function (e, contype, sessionId, consent) {
      // contype 2 = Intel AMT hardware desktop (no Windows sessions); 0 / null / 1 / 3 = the agent's desktop.
      if (contype !== 2 && (sessionId === undefined || sessionId === null)) { sessionId = tsid; }
      return original.call(this, e, contype, sessionId, consent);
    };
    wrapped.orbitSession = true;
    window.connectDesktop = wrapped;
    return true;
  }

  function badge() {
    if (!document.body || document.getElementById('orbitSessionBadge')) { return; }
    var b = document.createElement('div');
    b.id = 'orbitSessionBadge';
    b.setAttribute('role', 'status');
    b.textContent = 'Orbit: Windows session ' + tsid + ' (the session chosen in Orbit)';
    b.style.cssText = 'position:fixed;right:8px;bottom:8px;z-index:1000;padding:4px 8px;border-radius:4px;' +
      'background:rgba(0,0,0,0.7);color:#fff;font:12px sans-serif;pointer-events:none';
    document.body.appendChild(b);
  }

  function ready() {
    if (hook()) { badge(); }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', ready);
  } else {
    ready();
  }
})();
