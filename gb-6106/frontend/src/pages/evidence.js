import { api } from "../api/workbench.js";
import { errorText, field } from "../components/common/fields.js";
import { empty, pageHeading, section } from "../components/common/panel.js";
import { resultTable, table } from "../components/common/table.js";
import { VersionStates } from "../constants/states.js";
import { submit } from "../hooks/submit.js";
import { el } from "../utils/dom.js";
import { cell, download, time } from "../utils/format.js";

function reviewForm(id, saved) {
  const form = el("form", {id: "review-form"},
    field("复核意见", el("textarea", {name: "note", required: true, minlength: 3, maxlength: 500, rows: 3})),
    errorText(), el("button", {type: "submit"}, "签署复核"));
  submit(form, async values => saved(await api.submitReview(id, {note: values.get("note")})));
  return form;
}

function signature(review) {
  return el("div", {"data-testid": "reviewed", class: "signature"},
    el("strong", {}, `已签署 · ${review.actor}`), el("p", {}, review.note), el("time", {}, time(review.created_at)));
}

function directoryTable(title, directory) {
  const rows = directory.filter(item => item.live !== false);
  if (!rows.length) return el("div", {}, el("h3", {}, title), empty("该页没有活槽。"));
  return el("div", {}, el("h3", {}, title),
    table(["槽号", "履历", "偏移", "字节", ...(rows[0].note !== undefined ? ["备注"] : [])],
      rows.map(item => [
        item.slot, item.key, item.offset, item.length,
        ...(item.note !== undefined ? [item.note] : []),
      ]), title));
}

function lineageTable(lineage) {
  const flat = [];
  for (const step of lineage) {
    if (!step["槽位变化"].length) {
      flat.push([step["步骤"], step["操作"], step["履历"] || "—", "无变化", "—", "—", "—"]);
      continue;
    }
    for (const change of step["槽位变化"]) {
      flat.push([
        step["步骤"], step["操作"], change["履历"], change["状态"],
        change["槽号"], cell(change["原偏移"]), cell(change["现偏移"]),
      ]);
    }
  }
  return table(["步骤", "操作", "履历", "槽位变化", "槽号", "原偏移", "现偏移"], flat, "槽位变化血缘");
}

function provenancePanel(provenance) {
  if (!provenance) return null;
  return section("追溯地址表 · 版本与槽位",
    el("dl", {class: "metrics"},
      el("div", {}, el("dt", {}, "复演起点"), el("dd", {}, provenance.origin)),
      el("div", {}, el("dt", {}, "所用版本"),
        el("dd", {}, provenance.version_number
          ? `v${provenance.version_number} · ${VersionStates[provenance.version_status] || provenance.version_status}`
          : "未挂版本")),
      el("div", {}, el("dt", {}, "页容量"), el("dd", {}, cell(provenance.page_size))),
      el("div", {}, el("dt", {}, "空闲边界（起→止）"),
        el("dd", {}, `${cell(provenance.start_free_boundary)} → ${cell(provenance.end_free_boundary)}`)),
      el("div", {}, el("dt", {}, "碎片（起→止）"),
        el("dd", {}, `${cell(provenance.start_fragmented)} → ${cell(provenance.end_fragmented)}`))),
    directoryTable("起始槽目录（收页副本原槽号/偏移）", provenance.start_slot_directory),
    directoryTable("终止槽目录（重放后）", provenance.end_slot_directory));
}

export async function evidencePage(config, user, route) {
  const runs = (await api.runs()).filter(item => item.status === "done");
  const run = route.id ? await api.run(route.id) : runs[0];
  if (!run?.result) return el("div", {class: "page"},
    pageHeading(config.modules[3], null), empty("成功执行一个批次后可以查看、签核和下载证据。"),
    el("a", {href: "#runs"}, config.modules[2]));

  const review = await api.review(run.id);
  const issue = errorText();
  const button = el("button", {type: "button", onclick: async () => {
    button.disabled = true;
    issue.textContent = "";
    try {
      await download(await api.export(run.id), `evidence-${run.id}.json`);
    } catch (error) {
      issue.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  }}, "导出证据");
  const signing = el("div", {});
  signing.append(review ? signature(review) : user.role === "reviewer" ?
    reviewForm(run.id, data => signing.replaceChildren(signature(data))) : empty("待复核员签署。"));
  const options = el("select", {"aria-label": "选择已完成的批次", onchange: event => {
    location.hash = `evidence/${event.target.value}`;
  }}, runs.map(item => el("option", {
    value: item.id, selected: item.id === run.id,
  }, `#${item.id} v${item.version_number ?? "?"} ${item.case_title}`)));
  return el("div", {class: "page evidence"},
    pageHeading(config.modules[3], run.case_title, button),
    issue, options,
    el("section", {class: "feature evidence-summary"},
      el("div", {}, el("h2", {}, "批次判定"), el("p", {}, run.result.summary)),
      el("details", {}, el("summary", {}, "证据摘要"), el("code", {}, run.digest))),
    el("dl", {class: "metrics"}, Object.entries(run.result.metrics).map(([label, value]) =>
      el("div", {}, el("dt", {}, label), el("dd", {}, cell(value))))),
    provenancePanel(run.result.provenance),
    run.result.lineage?.length ? section("槽位变化血缘", lineageTable(run.result.lineage)) : null,
    section("业务结果明细", run.result.rows.length ? resultTable(run.result.rows) : empty("此批次无明细。")),
    section("复核签署", signing));
}
