import de from "./locales/de.json" with { type: "json" };
import en from "./locales/en.json" with { type: "json" };

const catalogs = { de, en };
const preference = document.cookie.split("; ").find((cookie) => cookie.startsWith("labrec_language="));
const preferred = [preference?.split("=")[1], ...navigator.languages, navigator.language];
export let language =
  preferred.map((tag) => tag?.toLowerCase().split("-")[0]).find((tag) => Object.hasOwn(catalogs, tag)) ||
  "de";

export function selectLanguage(next) {
  if (!Object.hasOwn(catalogs, next)) return;
  language = next;
  // The local Electron server uses a different port on each launch.
  document.cookie = "labrec_language=" + next + "; Path=/; Max-Age=31536000; SameSite=Strict";
}

export function t(key, values = {}) {
  const message = catalogs[language][key] ?? de[key] ?? key;
  return message.replace(/\{(\w+)\}/g, (token, name) => values[name] ?? token);
}

export function countLabel(key, count) {
  const category = count == null ? "other" : new Intl.PluralRules(language).select(count);
  return t(key + "." + category, { count: count == null ? "–" : count.toLocaleString(language) });
}

export function translatePage() {
  document.documentElement.lang = language;
  for (const node of document.querySelectorAll("[data-i18n]")) node.textContent = t(node.dataset.i18n);
  for (const attr of ["aria-label", "title", "placeholder", "alt"]) {
    for (const node of document.querySelectorAll("[data-i18n-" + attr + "]"))
      node.setAttribute(attr, t(node.getAttribute("data-i18n-" + attr)));
  }
}
