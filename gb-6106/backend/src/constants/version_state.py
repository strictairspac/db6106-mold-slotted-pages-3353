from enum import StrEnum


class VersionStatus(StrEnum):
    # 试运行校验中：旧的生效版继续接单，排队单仍用送单时那版。
    PENDING = "pending"
    # 校验通过并已替换旧版，新批次才允许使用。
    ACTIVE = "active"
    # 更正失败：永久保留，不影响当前生效版。
    REJECTED = "rejected"
    # 被更新的生效版替换下来的历史版本，仍可追溯。
    RETIRED = "retired"
