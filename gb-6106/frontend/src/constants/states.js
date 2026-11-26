export const States = Object.freeze({
  queued: "等待执行", done: "已完成", failed: "执行失败",
});

export const VersionStates = Object.freeze({
  pending: "试运行中", active: "生效中", rejected: "已退回", retired: "已退役",
});

export const Actions = Object.freeze({
  create_case: "登记资料", enqueue: "提交执行", done: "执行完成", failed: "执行失败",
  review: "复核签署", submit_version: "提交更正", promote_version: "版本转正",
  reject_version: "版本退回",
});
