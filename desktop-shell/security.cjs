/* The desktop frame grants only the selected room's main-frame microphone.
 * SPEC §6.5: a web page in a native frame never gains a second trust boundary. */
function roomURL(value) {
  const url = new URL(value);
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) {
    throw new Error('The desktop room must be an HTTP(S) URL without credentials');
  }
  return url;
}

function isLocalOrPrivateHost(hostname) {
  const host = String(hostname || '').toLowerCase().replace(/^\[|\]$/g, '').replace(/\.$/, '');
  if (!host) return false;
  if (host === 'localhost' || host === '::1') return true;
  const ipv4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (!ipv4) return false;
  const octets = ipv4.slice(1).map(Number);
  if (octets.some(n => n > 255)) return false;
  const [a, b] = octets;
  if (a === 127 || a === 10) return true;
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 192 && b === 168) return true;
  if (a === 100 && b >= 64 && b <= 127) return true; // CGNAT / Tailscale
  return false;
}

/** Whether a room URL is HTTPS or a local/private/WSL HTTP origin (MED-15). */
function isLocalOrPrivateOrigin(value) {
  try {
    const url = roomURL(value);
    if (url.protocol === 'https:') return true;
    return isLocalOrPrivateHost(url.hostname);
  } catch {
    return false;
  }
}

/** Whether Chromium's insecure-origin-as-secure flag may be applied (local/private HTTP only). */
function allowInsecureOriginForMic(value) {
  try {
    const url = roomURL(value);
    return url.protocol === 'http:' && isLocalOrPrivateHost(url.hostname);
  } catch {
    return false;
  }
}

function sameOrigin(value, origin) {
  try { return roomURL(value).origin === origin; } catch { return false; }
}

function guardWindow(win, selectedURL) {
  const origin = roomURL(selectedURL).origin;
  const trustedForMic = isLocalOrPrivateOrigin(selectedURL);
  const wc = win.webContents;
  const frameAllowed = (sender, details) => sender === wc &&
    details?.isMainFrame === true && sameOrigin(details.requestingUrl, origin) &&
    sameOrigin(wc.getURL(), origin);
  wc.session.setPermissionRequestHandler((sender, permission, done, details) => {
    done(trustedForMic && permission === 'media' && frameAllowed(sender, details) &&
      Array.isArray(details.mediaTypes) && details.mediaTypes.length > 0 &&
      details.mediaTypes.every(type => type === 'audio'));
  });
  wc.session.setPermissionCheckHandler((sender, permission, requestingOrigin, details) =>
    trustedForMic && permission === 'media' && frameAllowed(sender, details) &&
    sameOrigin(requestingOrigin, origin) && details.mediaType === 'audio');
  wc.session.setDisplayMediaRequestHandler((_request, done) => done({}));
  wc.setWindowOpenHandler(() => ({ action: 'deny' }));
  const navigate = (event, target) => {
    if (!sameOrigin(typeof target === 'string' ? target : event.url, origin)) event.preventDefault();
  };
  wc.on('will-navigate', navigate);
  wc.on('will-redirect', navigate);
  wc.on('will-frame-navigate', navigate);
}

module.exports = {
  allowInsecureOriginForMic,
  guardWindow,
  isLocalOrPrivateOrigin,
  roomURL,
  sameOrigin,
};
