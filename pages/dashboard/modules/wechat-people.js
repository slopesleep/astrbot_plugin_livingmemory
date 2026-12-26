import { esc } from "./utils.js";

const messages = {
  title: ["微信个人记忆", "WeChat personal memory", "Личная память WeChat", "WeChat 個人記憶"],
  note: ["按微信用户、机器人和人格整理。同一事实可有多个来源，群内提及只对相应群有效。", "Grouped by user, bot and persona. Group evidence applies only to its original group.", "По пользователю, боту и персоне. Групповые сведения относятся только к исходной группе.", "ユーザー・Bot・人格別に表示。グループでの発言はそのグループ限定です。"],
  who: ["人物", "Person", "Человек", "人物"],
  query: ["搜索事实", "Search facts", "Поиск фактов", "事実を検索"],
  go: ["查询", "Search", "Поиск", "検索"],
  loading: ["正在加载…", "Loading…", "Загрузка…", "読み込み中…"],
  empty: ["暂无匹配的有效记忆", "No matching active memories", "Нет подходящих активных записей", "該当する有効な記憶はありません"],
  error: ["读取失败，请重试", "Could not load. Try again.", "Не удалось загрузить. Повторите.", "読み込めませんでした。再試行してください。"],
  private: ["仅私聊", "Private only", "Только личные", "個別のみ"],
  group: ["群内提及", "Group", "В группе", "グループ"],
  both: ["私聊和群内均提及", "Private & group", "Личные и групповые", "個別とグループ"],
  dm: ["私聊", "Private", "Личный чат", "個別"],
  count: ["条事实", "facts", "фактов", "件の事実"],
  prev: ["上一页", "Previous", "Назад", "前へ"],
  next: ["下一页", "Next", "Далее", "次へ"],
};

function translate(key) {
  const lang = (document.documentElement.lang || "zh").split("-")[0];
  return messages[key][{ zh: 0, en: 1, ru: 2, ja: 3 }[lang] ?? 1];
}

function dateLabel(value) {
  if (!value) return "";
  const date = new Date(typeof value === "number" && value < 1e11 ? value * 1000 : value);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleString();
}

export function renderFacts(items, t = translate) {
  if (!items.length) return '<p class="text-tertiary">' + t("empty") + '</p>';
  return items.map(({ text, sources }) => {
    const group = sources.some(s => s.group);
    const kind = group ? (sources.some(s => !s.group) ? "both" : "group") : "private";
    const lines = sources.map(s => '<li>' + esc(s.group || t("dm")) + ' · ' +
      esc(dateLabel(s.at)) + ' · #' + esc(s.id) + '</li>').join("");
    return '<article><span class="wm-badge wm-' + kind + '">' + t(kind) +
      '</span><strong>' + esc(text) + '</strong><ul>' + lines + '</ul></article>';
  }).join("");
}

// Separate from the profile editor so source browsing never resets unsaved edits.
export function mountWeChatPeople(container, api) {
  if (!container?.before) return;
  const box = document.createElement("details");
  box.className = "wm-people";
  const t = translate;
  box.innerHTML = '<summary>' + t("title") + '</summary><p>' + t("note") +
    '</p><form><label class="profile-filter">' + t("who") + '<select class="input"></select></label>' +
    '<label class="profile-filter">' + t("query") + '<input class="input" type="search" maxlength="128"></label>' +
    '<button class="btn btn-secondary" type="submit">' + t("go") + '</button></form>' +
    '<div role="status"></div><div class="wm-facts"></div><footer></footer>';
  const select = box.querySelector("select");
  const input = box.querySelector("input");
  const status = box.querySelector('[role="status"]');
  const facts = box.querySelector(".wm-facts");
  const footer = box.querySelector("footer");
  let generation = 0;
  async function load(page = 1) {
    const request = ++generation;
    facts.replaceChildren();
    footer.replaceChildren();
    status.textContent = t("loading");
    try {
      const result = await api.get("profiles/wechat", { person: select.value, q: input.value.trim(), page });
      if (generation !== request) return;
      select.replaceChildren(...result.people.map(p => new Option(
        [p.sender, p.persona, p.adapter, p.account].filter(Boolean).join(" · "), p.id, false, result.selected === p.id)));
      status.textContent = result.total + " " + t("count");
      facts.innerHTML = renderFacts(result.items);
      if (result.pages > 1) {
        for (const [label, delta] of [["prev", -1], ["next", 1]]) {
          const btn = document.createElement("button");
          btn.className = "btn btn-sm btn-secondary";
          btn.textContent = t(label);
          const next = result.page + delta;
          btn.disabled = next < 1 || next > result.pages;
          btn.onclick = () => load(next);
          footer.append(btn);
          if (delta < 0) footer.append(result.page + " / " + result.pages);
        }
      }
    } catch {
      if (generation === request) status.textContent = t("error");
    }
  }
  box.ontoggle = () => {
    if (box.open) load();
    else {
      generation++;
      facts.replaceChildren();
      footer.replaceChildren();
    }
  };
  select.onchange = () => { input.value = ""; load(); };
  box.querySelector("form").onsubmit = e => { e.preventDefault(); load(); };
  container.before(box);
}
