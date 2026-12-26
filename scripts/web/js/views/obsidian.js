export function onActivate() {
  const iframe = document.getElementById("obsidian-iframe");
  const warning = document.getElementById("obsidian-insecure-warning");
  const link = document.getElementById("obsidian-direct-link");
  const isLocalhost = window.location.hostname === "localhost" || window.location.hostname === "127.0.0.1";
  const isSecure = window.isSecureContext;
  if (!isSecure && !isLocalhost) {
    iframe.style.display = "none";
    warning.style.display = "flex";
    link.href = "https://" + window.location.hostname + ":3001";
  } else {
    iframe.style.display = "block";
    warning.style.display = "none";
    if (!iframe.src) {
      iframe.src =
        window.location.protocol +
        "//" +
        window.location.hostname +
        (window.location.protocol === "https:" ? ":3001" : ":3000");
    }
  }
}
