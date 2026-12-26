import assert from "node:assert/strict";
import test from "node:test";
import { renderFacts } from "../../pages/dashboard/modules/wechat-people.js";

const t = key => key;
const dm = { group: "", id: 3 };
const room = { group: "A@chatroom", id: 5 };

test("facts retain independent private and group source badges", () => {
  const html = renderFacts([
    { text: "买了一只猫", sources: [dm, room] },
    { text: "猫叫布丁", sources: [dm] },
    { text: "分享了照片", sources: [room] },
  ], t);
  assert.match(html, /wm-both">both<\/span><strong>买了一只猫/);
  assert.match(html, /wm-private">private<\/span><strong>猫叫布丁/);
  assert.match(html, /wm-group">group<\/span><strong>分享了照片/);
  assert.equal(html.match(/A@chatroom/g).length, 2);
  assert.match(renderFacts([], t), />empty</);
});

test("text, group names and identifiers cannot inject HTML", () => {
  const html = renderFacts([
    { text: "<img>", sources: [{ group: "<script>", id: "<svg>" }] },
  ], t);
  assert.doesNotMatch(html, /<(?:img|script|svg)>/);
  for (const tag of ["img", "script", "svg"]) assert.ok(html.includes("&lt;" + tag + "&gt;"));
});
