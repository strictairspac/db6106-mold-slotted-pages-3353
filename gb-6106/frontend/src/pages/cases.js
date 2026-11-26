import { api } from "../api/workbench.js";
import { errorText, field } from "../components/common/fields.js";
import { empty, pageHeading, section } from "../components/common/panel.js";
import { table } from "../components/common/table.js";
import { VersionStates } from "../constants/states.js";
import { submit } from "../hooks/submit.js";
import { navigate } from "../router/router.js";
import { el } from "../utils/dom.js";

function versionBadge(status) {
  return el("span", {class: `version-badge version-${status}`}, VersionStates[status] || status);
}

function queueForm(config, caseItem, versions, onChanged) {
  const options = versions.map(version => el("option", {
    value: version.id,
    selected: version.status === "active",
  }, `v${version.number} · ${VersionStates[version.status] || version.status}`));
  const form = el("form", {class: "queue-form stack"},
    field("所用版本", el("select", {name: "version_id"}, options)),
    field(config.parameter_label, el("input", {
      name: "parameter", type: "number", min: 1, max: config.max_parameter,
      required: true, value: config.default_parameter,
    })),
    el("label", {class: "field inline"},
      el("input", {name: "trial", type: "checkbox"}), el("span", {}, "作为试运行提交（成功转正、失败退回）")),
    el("button", {type: "submit"}, "提交执行"), errorText());
  submit(form, async values => {
    const versionId = Number(values.get("version_id"));
    const run = await api.enqueue(caseItem.id, {
      parameter: Number(values.get("parameter")),
      version_id: versionId,
      trial: values.get("trial") === "on",
    });
    navigate(`runs/${run.id}`);
    onChanged();
  });
  return form;
}

function revisionForm(caseItem, selected, onChanged) {
  const data = selected ? JSON.stringify(selected.payload, null, 2) : "{}";
  const form = el("form", {id: "version-form", class: "stack"},
    field("更正说明", el("input", {name: "note", maxlength: 420, placeholder: "本次更正/收页副本的来源"})),
    field("变更单内容（可含 snapshot 收页副本）",
      el("textarea", {name: "payload", spellcheck: "false", required: true, rows: 12}, data),
      "支持 {\"snapshot\": {...}, \"operations\": [...]}；副本越界、重叠或备注损坏会整份退回。"),
    errorText(), el("button", {type: "submit"}, "提交更正（试运行）"));
  submit(form, async values => {
    let payload;
    try {
      payload = JSON.parse(values.get("payload"));
    } catch {
      throw new Error("资料 JSON 无法解析，请检查括号、引号和逗号");
    }
    await api.submitVersion(caseItem.id, {payload, note: values.get("note") || "页面提交更正"});
    onChanged();
  });
  return form;
}

function registration(config, selected) {
  const data = selected ? JSON.stringify(selected.payload, null, 2) : "{}";
  const form = el("form", {id: "case-form"},
    field("名称", el("input", {
      name: "title", required: true, minlength: 2, maxlength: 120,
      value: selected ? `${selected.title} · 复演` : "",
    })),
    field("说明", el("input", {name: "description", maxlength: 420, value: selected?.description || ""})),
    field(`${config.unit}内容`, el("textarea", {name: "payload", spellcheck: "false", required: true, rows: 12}, data),
      selected ? "可保留演示数据，也可粘贴收页副本后保存。" : "输入业务 JSON，可包含 snapshot 收页副本。"),
    errorText(), el("button", {type: "submit"}, "保存资料"));
  submit(form, async values => {
    let payload;
    try {
      payload = JSON.parse(values.get("payload"));
    } catch {
      throw new Error("资料 JSON 无法解析，请检查括号、引号和逗号");
    }
    const entry = await api.createCase({
      title: values.get("title"), description: values.get("description"), payload,
    });
    navigate(`cases/${entry.id}`);
  });
  return form;
}

export async function casesPage(config, user, route) {
  const operator = user.role === "operator";
  const mount = el("div", {class: "page"});

  async function render() {
    const allCases = await api.cases();
    const selected = allCases.find(item => item.id === route.id) ?? allCases.at(-1);
    const versions = selected ? await api.versions(selected.id) : [];
    const active = versions.find(v => v.status === "active");
    const pending = versions.filter(v => v.status === "pending");

    const directory = table(
      ["编号", "名称", "生效版", "试运行", "操作"],
      allCases.map(item => [
        item.code, item.title,
        item.active_version ? `v${item.active_version}` : "—",
        item.pending_version ? `v${item.pending_version}` : "—",
        el("a", {
          href: `#cases/${item.id}`,
          "aria-current": item.id === selected?.id ? "true" : null,
        }, "选用"),
      ]),
      "资料目录",
    );

    const versionTable = versions.length ? table(
      ["版本", "状态", "digest", "登记人", "说明"],
      versions.map(v => [
        `v${v.number}`, versionBadge(v.status),
        el("code", {}, v.digest.slice(0, 12)), v.created_by, v.note || "—",
      ]),
      "版本目录",
    ) : empty("还没有版本。");

    const detail = selected ? el("div", {class: "stack"},
      el("p", {}, selected.description),
      section("版本目录", versionTable),
      operator
        ? section("提交执行 / 试运行", queueForm(config, selected, versions, render))
        : empty("当前账号可查看此资料。"),
      el("details", {}, el("summary", {}, "查看生效版业务数据"),
        el("pre", {}, JSON.stringify(active?.payload ?? selected.payload, null, 2))),
      operator ? section("登记更正（收页副本）", revisionForm(selected, active, render)) : null,
    ) : empty("先登记一条资料，再提交执行。");

    mount.replaceChildren(
      pageHeading(config.modules[1], `${config.unit} · ${config.fixture}`),
      section("资料目录", allCases.length ? directory : empty("这里还没有资料。")),
      el("div", {class: "split case-split"},
        section(selected ? selected.title : "等待选择资料", detail),
        operator ? section("登记新资料", registration(config, selected)) : null),
      pending.length ? el("p", {class: "hint"},
        `有 ${pending.length} 个版本正在试运行；验过前仍按生效版接单，排队单钉住送单时的版本。`) : null,
    );
  }

  await render();
  return mount;
}
