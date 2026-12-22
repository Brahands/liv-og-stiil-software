// Log ind med Face ID / Touch ID / Windows Hello (adgangsnøgler). Bruges på login-siden og under Min konto.
(function () {
  const b64 = {
    tilBytes(s) {
      s = s.replace(/-/g, "+").replace(/_/g, "/");
      while (s.length % 4) s += "=";
      return Uint8Array.from(atob(s), c => c.charCodeAt(0));
    },
    fraBytes(buf) {
      let s = "";
      new Uint8Array(buf).forEach(b => { s += String.fromCharCode(b); });
      return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    },
  };

  async function post(url, felter) {
    const fd = new FormData();
    Object.entries(felter).forEach(([k, v]) => fd.append(k, v));
    const r = await fetch(url, { method: "POST", body: fd, credentials: "same-origin" });
    let svar = {};
    try { svar = await r.json(); } catch (e) { /* ikke json */ }
    if (!r.ok) throw new Error(svar.fejl || "Noget gik galt. Prøv igen.");
    return svar;
  }

  function vis(fejlfelt, tekst) {
    if (!fejlfelt) return alert(tekst);
    fejlfelt.textContent = tekst;
    fejlfelt.hidden = !tekst;
  }

  window.faceIdUnderstoettet = () => !!(window.PublicKeyCredential && navigator.credentials);

  // Slå Face ID til for den indloggede bruger på denne enhed
  window.faceIdSlaaTil = async function (csrf, fejlfelt) {
    vis(fejlfelt, "");
    try {
      const o = await post("/konto/face-id/start", { csrf });
      o.challenge = b64.tilBytes(o.challenge);
      o.user.id = b64.tilBytes(o.user.id);
      (o.excludeCredentials || []).forEach(c => { c.id = b64.tilBytes(c.id); });
      const k = await navigator.credentials.create({ publicKey: o });
      const data = {
        id: k.id, rawId: b64.fraBytes(k.rawId), type: k.type,
        response: {
          clientDataJSON: b64.fraBytes(k.response.clientDataJSON),
          attestationObject: b64.fraBytes(k.response.attestationObject),
          transports: k.response.getTransports ? k.response.getTransports() : [],
        },
        clientExtensionResults: k.getClientExtensionResults ? k.getClientExtensionResults() : {},
      };
      const svar = await post("/konto/face-id/gem", { csrf, data: JSON.stringify(data) });
      location.href = svar.videre || "/konto";
    } catch (e) {
      vis(fejlfelt, e.name === "NotAllowedError" ? "Face ID blev afbrudt. Prøv igen." :
        e.name === "InvalidStateError" ? "Face ID er allerede slået til på denne enhed." : e.message);
    }
  };

  // Log ind med Face ID
  window.faceIdLogInd = async function (csrf, videre, fejlfelt) {
    vis(fejlfelt, "");
    try {
      const o = await post("/login/face-id/start", { csrf });
      o.challenge = b64.tilBytes(o.challenge);
      (o.allowCredentials || []).forEach(c => { c.id = b64.tilBytes(c.id); });
      const k = await navigator.credentials.get({ publicKey: o });
      const data = {
        id: k.id, rawId: b64.fraBytes(k.rawId), type: k.type,
        response: {
          clientDataJSON: b64.fraBytes(k.response.clientDataJSON),
          authenticatorData: b64.fraBytes(k.response.authenticatorData),
          signature: b64.fraBytes(k.response.signature),
          userHandle: k.response.userHandle ? b64.fraBytes(k.response.userHandle) : null,
        },
        clientExtensionResults: k.getClientExtensionResults ? k.getClientExtensionResults() : {},
      };
      const svar = await post("/login/face-id", { csrf, videre, data: JSON.stringify(data) });
      location.href = svar.videre || "/";
    } catch (e) {
      vis(fejlfelt, e.name === "NotAllowedError" ? "Face ID blev afbrudt, eller der er ikke slået Face ID til på denne enhed endnu." : e.message);
    }
  };
})();
