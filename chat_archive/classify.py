"""规则打标：对话类型 / 主题 / 状态 / 标签。

MVP 阶段全部用关键词规则，不调用任何模型；
规则表即数据，后续可在 UI / 配置文件中增删。
"""
from __future__ import annotations

import re

# (key, 显示名, 命中关键词) —— 按命中次数加权，平局按顺序
CATEGORY_RULES = [
    ('debug', '排查', ('排查', '定位', '复现', '报错', '堆栈', '为空', '异常',
                       'ora-', '404', '500', '502', '不生效', '失效', '缺失',
                       '超时', '查不到', '看不到', '不一致', '失败', '问题',
                       '错误', 'fix', 'bug', '定位到', '根因')),
    ('ops', '运维', ('上线', '脚本', '回滚', '迁移', '备份', '部署', '发布',
                     '执行', '刷数', '整理', '运维')),
    ('release', '上线评估', ('影响面', '回归', '灰度', '发布顺序', '评估',
                            '上线影响', '风险')),
    ('dev', '开发', ('新增', '改造', '开发', '接口', 'vo', '字段',
                    'controller', 'service', 'mapper', '实现', '重构', '功能')),
    ('doc', '文档', ('方案', '文档', '说明', '周报', '原型', '设计', '记录',
                    '梳理', '评审')),
]

TOPIC_RULES = [
    ('工单与审批流', ('工单', '审批', '流程', '退回', '待办', '办理人',
                     'flowable', 'bpmn', '抄送', '转办', '监听器')),
    ('系统消息', ('sys_message', 'sysmessage', '消息', '待阅', '推送',
                 '通知', '闭包', 'msg_key')),
    ('登录与认证', ('登录', '认证', 'oauth', 'oidc', '302', 'token',
                   '单点', 'sso', '免登', 'jwt')),
    ('权限与角色', ('权限', '数据权限', '区域', '角色', '鉴权', '越权')),
    ('数据与检索', ('sql', '索引', '分词', '查询', '分页', '缓存',
                   '事务', '迁移')),
    ('部署与发布', ('部署', '发布', '灰度', '回滚', '打包', '容器',
                   '流水线', '上线')),
    ('git 与网络', ('git', '提交', 'push', 'pull', '内网', '代理', 'github',
                   'nexus', '分支', '合并', 'cherry-pick')),
    ('日志与监控', ('日志', '控制台', '监控', '告警', '指标', 'trace')),
    ('环境与工具链', ('maven', '编译', '离线', 'javac', '启动', '环境',
                     'docker', '依赖', '配置')),
]

FOLLOWUP_MARKS = ('待确认', '待验证', '待评审', '待业务', '下一步', '遗留',
                  '待定', '待排期', '待用户', '待生产', 'todo')

CATEGORY_NAMES = {k: n for k, n, _ in CATEGORY_RULES}
CATEGORY_NAMES['other'] = '待归类'

# 任务式/无信息量标题：ai-title 照搬了任务名（如「运行日志查询脚本任务」
# 「执行日志控制台」）或本身就是「开始新对话」——展示时应让位给内容标题
_TASK_TITLE_RE = re.compile(
    r'^(运行|执行|触发|调度|开始|处理|启动|调用|打开|查看|导出|导入|'
    r'部署|推送|拉取|测试|调试|重新).{0,24}'
    r'(任务|作业|job|脚本|流程|同步|控制台|命令|工具|日志|面板|看板)$',
    re.IGNORECASE)
_WEAK_TITLES = {'开始新对话', '新对话', '继续', '新的对话', 'untitled', ''}


def is_weak_title(title: str) -> bool:
    """原标题是否没有信息量（任务名/默认短标题），需要内容标题顶替展示。"""
    t = (title or '').strip()
    if t.lower() in _WEAK_TITLES:
        return True
    if _TASK_TITLE_RE.match(t):
        return True
    return len(t) < 6


def _score(text: str, keywords) -> int:
    return sum(text.count(k) for k in keywords)


def classify_category(text: str) -> str:
    low = (text or '').lower()
    best, best_score = 'other', 0
    for key, _name, kws in CATEGORY_RULES:
        s = _score(low, kws)
        if s > best_score:
            best, best_score = key, s
    return best


def classify_topic(text: str):
    low = (text or '').lower()
    best, best_score = None, 0
    for name, kws in TOPIC_RULES:
        s = _score(low, kws)
        if s > best_score:
            best, best_score = name, s
    return best


def classify_status(text: str, msg_count: int) -> str:
    low = (text or '').lower()
    if any(m in low for m in FOLLOWUP_MARKS):
        return 'followup'
    if msg_count <= 2:
        return 'open'
    return 'resolved'


def extract_tags(text: str, category: str, topic, files) -> list:
    """标签 = 类型名 + 主题 + 文件名 basename（去重保序，限量）。"""
    tags = []
    if category in CATEGORY_NAMES:
        tags.append(CATEGORY_NAMES[category])
    if topic:
        tags.append(topic)
    for f in files[:20]:
        base = re.sub(r'.*/', '', f)
        base = re.sub(r'\.[a-zA-Z0-9]+$', '', base)
        if base and base not in tags:
            tags.append(base)
    return tags[:12]
