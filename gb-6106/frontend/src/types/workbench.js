/**
 * @typedef {{id:number, code:string, title:string, description:string, payload:Object,
 *   created_by:string, active_version:number|null, pending_version:number|null}} Case
 * @typedef {{id:number, case_id:number, number:number, status:string, digest:string,
 *   created_by:string, created_at:number, verified_at:number|null, note:string|null, payload:Object}} CaseVersion
 * @typedef {{id:number, case_id:number, version_id:number|null, case_title:string,
 *   version_number:number|null, version_status:string|null, version_digest:string|null,
 *   status:string, parameter:number, result:Object|null, pinned:number, promotion:string|null}} Run
 * @typedef {{run_id:number, actor:string, note:string, created_at:number}} Review
 */

/** Reject a malformed configuration before rendering its navigation. */
export function validateConfig(config) {
  if (!config || !Array.isArray(config.modules) || config.modules.length !== 4 ||
      !Number.isInteger(config.default_parameter) || !config.title) {
    throw new Error("工作台配置不完整");
  }
  return config;
}
