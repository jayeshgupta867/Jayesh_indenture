// Passkey helpers and step-up confirmation. No framework, no build step.
const b64u = {
  enc: buf => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,''),
  dec: s => Uint8Array.from(atob(s.replace(/-/g,'+').replace(/_/g,'/') + '==='.slice((s.length+3)%4)), c => c.charCodeAt(0)),
};
const csrf = () => document.querySelector('meta[name=csrf]')?.content || '';
async function post(url, body) {
  const r = await fetch(url, {method:'POST', headers:{'Content-Type':'application/json','X-CSRF':csrf()}, body: JSON.stringify(body||{})});
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
  return j;
}
async function passkeyGet(optionsUrl, verifyUrl) {
  const o = await post(optionsUrl);
  const cred = await navigator.credentials.get({publicKey: {
    challenge: b64u.dec(o.challenge), rpId: o.rpId, timeout: o.timeout, userVerification: o.userVerification,
    allowCredentials: o.allowCredentials.map(c => ({type: 'public-key', id: b64u.dec(c.id)}))}});
  return post(verifyUrl, {id: cred.id, clientDataJSON: b64u.enc(cred.response.clientDataJSON),
    authenticatorData: b64u.enc(cred.response.authenticatorData), signature: b64u.enc(cred.response.signature)});
}
async function passkeyCreate(label) {
  const o = await post('/security/passkey/options');
  const cred = await navigator.credentials.create({publicKey: {
    challenge: b64u.dec(o.challenge), rp: o.rp, timeout: o.timeout, attestation: o.attestation,
    user: {id: b64u.dec(o.user.id), name: o.user.name, displayName: o.user.displayName},
    pubKeyCredParams: o.pubKeyCredParams, authenticatorSelection: o.authenticatorSelection,
    excludeCredentials: o.excludeCredentials.map(c => ({type:'public-key', id: b64u.dec(c.id)}))}});
  return post('/security/passkey/register', {label, clientDataJSON: b64u.enc(cred.response.clientDataJSON),
    attestationObject: b64u.enc(cred.response.attestationObject)});
}
function say(el, msg, bad) { if (el) { el.textContent = msg; el.className = 'flash ' + (bad ? 'err' : 'ok'); } }
document.addEventListener('DOMContentLoaded', () => {
  const s = document.getElementById('passkey-signin');
  if (s) s.addEventListener('click', async () => {
    try { const r = await passkeyGet('/auth/passkey/options', '/auth/passkey/verify'); location = r.next || '/'; }
    catch (e) { say(document.getElementById('msg'), 'Passkey sign-in failed: ' + e.message, true); }
  });
  const reg = document.getElementById('passkey-register');
  if (reg) reg.addEventListener('click', async () => {
    try { await passkeyCreate(document.getElementById('passkey-label').value || 'Passkey'); location.reload(); }
    catch (e) { say(document.getElementById('msg'), 'Could not add passkey: ' + e.message, true); }
  });
  // Sensitive forms: confirm with a passkey first (the server enforces it either way).
  document.querySelectorAll('form[data-stepup]').forEach(f => f.addEventListener('submit', async ev => {
    if (f.dataset.confirmed || document.body.dataset.stepup !== '1') return;
    ev.preventDefault();
    try { await passkeyGet('/stepup/options', '/stepup/verify'); f.dataset.confirmed = '1'; f.submit(); }
    catch (e) { say(document.getElementById('msg'), 'Passkey confirmation failed: ' + e.message, true); }
  }));
});
