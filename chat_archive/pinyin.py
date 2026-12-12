"""查询拼音扩展：把「gd / gongdan」这类纯字母查询词展开为中文二元组。

索引里只有中文与英文词，中文查询若打拼音会零命中。本模块内置一份
**从真实语料高频词整理的领域词典**（词 → 音节拼音），查询时做扩展：
首字母（gd）与全拼（gongdan）都认；一个缩写对应多个词时全部展开
（交给 OR 语义消歧）。词表故意小而准——只收本库真实出现过的领域词，
不做通用中文拼音库。
"""
from __future__ import annotations

import re

# 词 → 音节拼音（音节间空格；一个缩写对应多个词时全部展开）
_PINYIN = {
    # 业务域（本库高频）
    '工单': 'gong dan', '审批': 'shen pi', '退货': 'tui huo',
    '订单': 'ding dan', '客户': 'ke hu', '商品': 'shang pin',
    '上线': 'shang xian', '平台': 'ping tai', '报错': 'bao cuo',
    '错误': 'cuo wu', '排查': 'pai cha', '定时': 'ding shi',
    '待办': 'dai ban', '消息': 'xiao xi', '微信': 'wei xin',
    '重复': 'chong fu', '规则': 'gui ze', '权限': 'quan xian',
    '用户': 'yong hu', '字段': 'zi duan', '接口': 'jie kou',
    '服务': 'fu wu', '配置': 'pei zhi', '任务': 'ren wu',
    '问题': 'wen ti', '处理': 'chu li', '脚本': 'jiao ben',
    '登录': 'deng lu', '工作': 'gong zuo', '修改': 'xiu gai',
    '执行': 'zhi xing', '页面': 'ye mian', '内容': 'nei rong',
    '提交': 'ti jiao', '程序': 'cheng xu', '模型': 'mo xing',
    '方案': 'fang an', '系统': 'xi tong', '文档': 'wen dang',
    '日志': 'ri zhi', '逻辑': 'luo ji', '标题': 'biao ti',
    '设计': 'she ji', '列表': 'lie biao', '申请': 'shen qing',
    '状态': 'zhuang tai', '业务': 'ye wu', '改动': 'gai dong',
    '运行': 'yun xing', '调用': 'diao yong', '导致': 'dao zhi',
    '记录': 'ji lu', '创建': 'chuang jian', '返回': 'fan hui',
    '仓库': 'cang ku', '流程': 'liu cheng', '结论': 'jie lun',
    '改造': 'gai zao', '编译': 'bian yi', '前端': 'qian duan',
    '本地': 'ben di', '后端': 'hou duan', '租户': 'zhu hu',
    '生成': 'sheng cheng', '更新': 'geng xin', '环境': 'huan jing',
    '点击': 'dian ji', '包含': 'bao han', '分支': 'fen zhi',
    '目录': 'mu lu', '文件': 'wen jian', '数据': 'shu ju',
    '分析': 'fen xi', '代码': 'dai ma', '项目': 'xiang mu',
    '查询': 'cha xun', '依赖': 'yi lai', '条件': 'tiao jian',
    '方法': 'fang fa', '重新': 'chong xin', '无法': 'wu fa',
    '根据': 'gen ju', '通过': 'tong guo', '需要': 'xu yao',
    '推送': 'tui song', '发票': 'fa piao', '税务': 'shui wu',
    '申报': 'shen bao', '模板': 'mo ban', '同步': 'tong bu',
    '缓存': 'huan cun', '索引': 'suo yin', '搜索': 'sou suo',
    '归档': 'gui dang', '对话': 'dui hua', '会话': 'hui hua',
    '测试': 'ce shi', '发布': 'fa bu', '版本': 'ban ben',
    '回滚': 'hui gun', '迁移': 'qian yi', '工具': 'gong ju',
    '命令': 'ming ling', '按钮': 'an niu', '弹窗': 'dan chuang',
    '样式': 'yang shi', '组件': 'zu jian', '布局': 'bu ju',
    '交互': 'jiao hu', '体验': 'ti yan', '浮层': 'fu ceng',
    '快捷键': 'kuai jie jian', '托盘': 'tuo pan', '图标': 'tu biao',
    '打包': 'da bao', '安装': 'an zhuang', '启动': 'qi dong',
    '进程': 'jin cheng', '端口': 'duan kou', '网络': 'wang luo',
    '数据库': 'shu ju ku', '自动化': 'zi dong hua', '智能': 'zhi neng',
    '提示': 'ti shi', '补丁': 'bu ding', '落地': 'luo di',
    '联调': 'lian tiao', '验收': 'yan shou', '重构': 'chong gou',
    '优化': 'you hua', '性能': 'xing neng', '耗时': 'hao shi',
    '并发': 'bing fa', '异常': 'yi chang',
}

_FULL = {}      # 无空格全拼 → 词
_INITIALS = {}  # 音节首字母 → [词]
for _w, _p in _PINYIN.items():
    _FULL.setdefault(_p.replace(' ', ''), _w)
    ini = ''.join(syl[0] for syl in _p.split())
    _INITIALS.setdefault(ini, []).append(_w)

_LATIN_RE = re.compile(r'^[a-z]+$')


def expand_tokens(tokens):
    """纯字母 token 尝试展开为中文词；非字母或无命中原样保留。"""
    out = []
    for t in tokens:
        low = t.lower()
        if _LATIN_RE.match(low):
            if low in _FULL:
                out.append(_FULL[low])
                continue
            if low in _INITIALS:
                out.extend(_INITIALS[low])
                continue
        out.append(t)
    return out
