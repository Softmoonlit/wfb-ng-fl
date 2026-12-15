#!/usr/bin/env python3
"""正式数据通过复核后，将交付记录写入论文工单。"""
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

ISSUE_NAME = '08-按定案方案完成真机实验采集并交付结果数据.md'


def replace_checked(path, previous, updated):
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
        staged = Path(stream.name)
        stream.write(updated)
    try:
        staged.chmod(path.stat().st_mode & 0o777)
        if path.read_text() != previous:
            raise RuntimeError(f'文件刚被修改，请根据复核记录更新 {path}')
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def publish(batch, effort):
    formal = batch / 'formal'
    verification = formal / 'delivery-verification.json'
    facts = json.loads(verification.read_text())
    assert facts['verified_attempts'] == 6 and facts['planned_rounds'] == 48
    assert len(facts['attempts']) == 6
    assert (batch / 'formal.exit').read_text().strip() == '0'
    completed_attempts = facts['complete_attempts']
    completed_rounds = facts['verified_rounds']
    names = {'high': '高速', 'low-mcs': '低 MCS', 'third': '窄带宽'}
    summaries = []
    for profile, name in names.items():
        attempts = [job for job in facts['attempts'] if job['profile'] == profile]
        successes = sum(job['execution_result'] == 'succeeded' for job in attempts)
        rounds = sum(job['rounds'] for job in attempts)
        summaries.append(f'{name}组 {successes}/{len(attempts)} 次，{rounds}/{sum(job["planned_rounds"] for job in attempts)} 轮')
    summaries_text = '。'.join(summaries)
    failures = []
    for job in facts['attempts']:
        for row in job['failed_rounds']:
            missing = '、'.join(f'fl{node:02d}' for node in row['missing_nodes'])
            failures.append(f'- `{job["job_id"]}` 第 {row["round"]} 轮失败。服务端记录 `{job["reason"]}`（{job["error"]}），缺失更新节点为 {missing}。五端恢复待命。')
    figure5_profiles = '、'.join(names[key] for key in facts['figure5_paired_profiles'])
    figure5_text = (f'Figure 5 双次重复均值覆盖{figure5_profiles}组。各次作业单独的轨迹保留在逐轮汇总。'
                    if figure5_profiles else '各次作业的准确率轨迹保留在逐轮汇总。')
    evidence_summary = '\n'.join(failures)
    delivery_complete = completed_rounds == facts['planned_rounds']
    scope_text = '' if delivery_complete else '完整重复次数不足的配置保留实测轨迹与失败记录，交由作者审阅。'
    gap_hours, gap_minutes = divmod(round(facts['inter_block_gap_seconds'] / 60), 60)
    issue = effort / 'issues' / ISSUE_NAME
    map_path = effort / 'map.md'
    attempt_link = f'[全部作业与完成率]({formal / "attempts.csv"})'
    answer = f'''## Answer

fl00 与 fl01–fl05 按交替区组完成六次正式 CIFAR-10 同步 FedAvg 采集尝试。完整作业 {completed_attempts}/6 次，完成 {completed_rounds}/48 轮。{summaries_text}。六次作业均确认五端恢复待命。{scope_text} [交付复核]({verification})

- 三组冻结参数、统一超时预算及等量通信准入记录见[冻结清单]({batch / 'freeze.json'})和[预算核验]({batch / 'formal-budget.json'})。六台配置读回和逐端接收统计见各作业的 `boards.json` 与 `job-receivers.json`，客户端统计取自作业进程归档。[各次作业证据目录]({formal})
- 服务端各阶段时间戳、各端本地训练时长与测试准确率见各作业的 `rounds.json` 与 `terminal.json`。图表输入见 [Figure 4 四段耗时]({formal / 'figure4.csv'})、[Figure 5 准确率与累计用时]({formal / 'figure5.csv'})及[逐轮汇总]({formal / 'rounds.csv'})。
- 全部尝试的终态、完成率和缺失节点见[全部作业与完成率]({formal / 'attempts.csv'})及[失败轮次记录]({formal / 'failed-rounds.json'})。
{evidence_summary}

图 4 采用逐段中位数。堆叠总高度为各段中位数之和，实测整轮中位数在同一张表单列。{figure5_text}窄带宽组采用 8,000 kbps 下行注入速率，两组 40 MHz 采用 18,000 kbps。接收端的档位一致率以天线接收样本为分母。区组二启动前，客户端保留沙箱触发磁盘准入阻断，迁移并校验后恢复采集。两区组之间的间隔为 {gap_hours} 小时 {gap_minutes} 分，纳入对时段干扰的讨论。 [首次准入记录]({batch / 'preflight-blocked-b2-third'})

'''
    text = issue.read_text()
    if str(verification) not in text:
        assert text.count('\nStatus: claimed\n') == text.count('\n## Comments\n') == 1
        assert '\n## Answer\n' not in text
        status = 'resolved' if delivery_complete else 'need-for-review'
        updated = text.replace('\nStatus: claimed\n', f'\nStatus: {status}\n')
        updated = updated.replace('\n## Comments\n', f'\n{answer}## Comments\n')
        replace_checked(issue, text, updated)
    decision = (f'- [按定案方案完成真机实验采集并交付结果数据](issues/{ISSUE_NAME})'
                f'记录五端固定拓扑、三组无线配置的六次 CIFAR-10 同步 FedAvg 尝试，'
                f'完整作业 {completed_attempts}/6 次，完成 {completed_rounds}/48 轮。逐轮数据、生效读回、对端接收证据及 Figure 4–5 数据见工单。{attempt_link}\n')
    text = map_path.read_text()
    if delivery_complete and f'(issues/{ISSUE_NAME})' not in text:
        assert text.count('\n## Not yet specified\n') == 1
        updated = text.replace('\n## Not yet specified\n', f'{decision}\n## Not yet specified\n')
        replace_checked(map_path, text, updated)
    print(f'已填写工单 {issue}', flush=True)


if __name__ == '__main__':
    publish(*map(Path, sys.argv[1:]))
