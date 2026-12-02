'use strict';

// 状态/阶段中文标签与时间、进度工具。
// 枚举覆盖 CONTRACT.md §3.1/§3.2 全量；未知值兜底原文。
// 纯函数模块，顶层不访问 wx。

const STATUS_LABELS = {
  drilling: '构思中',
  writing: '创作中',
  building: '准备出片',
  gate: '等你确认',
  rendering: '出片中',
  paused: '已暂停',
  done: '已完成',
  error: '出错了'
};

const PHASE_LABELS = {
  // 钻问/锁定
  drill_think: '正在想方向',
  drill_wait: '等你回答',
  lock_wait: '锁定细节',
  aspect_wait: '选画幅',
  // 写作
  writing: '写剧本分镜',
  building: '准备出片',
  // 门
  gate_intel: '情报确认',
  gate_script: '剧本门',
  gate_asset: '资产门',
  gate_storyboard: '分镜门',
  gate_seam: '衔接门',
  gate_feed: '投喂门',
  gate_machine: '技术检查',
  gate_fail: '需要你处理',
  // 出片
  images: '生成画面',
  videos: '生成镜头',
  join: '拼接成片',
  audio: '制作声轨',
  subtitles: '生成字幕',
  done: '成片完成',
  retry: '重试中',
  reconnect: '重新连接',
  // 停点
  prompts_ready: '提示词就绪',
  paused: '已暂停',
  error: '出错了',
  // Debug（未开调试不会遇到）
  intent_debug: '意图调试',
  prompt_debug: '提示词调试',
  image_debug: '图片调试',
  llm_debug: '模型调试',
  prompt: '提示词修整'
};

function statusLabel(status) {
  const key = String(status == null ? '' : status);
  if (!key) return '准备中';
  return STATUS_LABELS[key] || key;
}

function phaseLabel(phase) {
  const key = String(phase == null ? '' : phase);
  if (!key) return '准备中';
  return PHASE_LABELS[key] || key;
}

function clampPercent(n) {
  const value = Number(n);
  if (!isFinite(value)) return 0;
  return Math.min(100, Math.max(0, Math.round(value)));
}

// ISO8601 带时区偏移，new Date 可直接解析。
function timeAgo(iso) {
  if (!iso) return '';
  const t = Date.parse(iso);
  if (isNaN(t)) return '';
  const diff = Date.now() - t;
  if (diff < 60 * 1000) return '刚刚';
  const minutes = Math.floor(diff / (60 * 1000));
  if (minutes < 60) return minutes + '分钟前';
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return hours + '小时前';
  const days = Math.floor(hours / 24);
  if (days < 7) return days + '天前';
  const d = new Date(t);
  const now = new Date();
  const md = (d.getMonth() + 1) + '月' + d.getDate() + '日';
  return d.getFullYear() === now.getFullYear() ? md : d.getFullYear() + '年' + md;
}

module.exports = {
  statusLabel: statusLabel,
  phaseLabel: phaseLabel,
  timeAgo: timeAgo,
  clampPercent: clampPercent
};
