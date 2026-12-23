// Project Site Kit v2: header rule on scroll, current section in the nav and the phone bar, copy with a toast.
(() => {
  const root = document.documentElement;

  // Header: a rule appears once the page moves.
  const onScroll = () => root.toggleAttribute("data-scrolled", scrollY > 8);
  addEventListener("scroll", onScroll, { passive: true });
  onScroll();

  // The current section's link is marked in the top nav and the bottom bar.
  const links = [...document.querySelectorAll('.nav-links a[href^="#"], .mobile-nav-links a[href^="#"]')];
  const setCurrent = (id) => {
    links.forEach((a) => a.setAttribute("aria-current", String(a.getAttribute("href") === "#" + id)));
  };
  const sections = [...new Set(links.map((a) => a.getAttribute("href").slice(1)))].map((id) => document.getElementById(id)).filter(Boolean);
  const spy = () => {
    const y = scrollY + parseFloat(getComputedStyle(root).scrollPaddingTop || "0") + 8;
    let current = null;
    for (const s of sections) if (s.offsetTop <= y) current = s.id;
    if (innerHeight + scrollY >= root.scrollHeight - 2 && sections.length) current = sections.at(-1).id;
    setCurrent(current);
  };
  addEventListener("scroll", spy, { passive: true });
  document.fonts?.ready.then(spy);
  spy();

  // Copy buttons: <button data-copy="text">. Shows a toast; never opens another app.
  const region = document.querySelector(".toast-region") || document.body.appendChild(Object.assign(document.createElement("div"), { className: "toast-region", role: "status" }));
  let timer;
  window.kitToast = (text) => {
    region.replaceChildren();
    const t = document.createElement("div");
    t.className = "toast";
    t.append(text);
    region.append(t);
    clearTimeout(timer);
    timer = setTimeout(() => region.replaceChildren(), 2400);
  };
  document.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-copy]");
    if (!b) return;
    try { await navigator.clipboard.writeText(b.dataset.copy); kitToast(b.dataset.copyToast || "Copied"); }
    catch { kitToast("Select the text to copy it"); }
  });
})();
