// 桌面端退出时要清理的 PID（纯函数，可独立单测；不 require electron，node 直接跑）。
// 只清理「自己 spawn 的服务进程」：复用模式下接管的外部 8765（常见为
// start-webapp.bat 独立启动、上面挂着正在跑的任务）绝不能杀 —— 关一次窗口
// 就把外部服务连同整棵任务子进程 taskkill /T /F，任务会停在 running、产物半写。
function pidsToKill(serverProc, reusedServerPid) {
  const pids = [];
  if (serverProc && !serverProc.killed && serverProc.pid) pids.push(serverProc.pid);
  // reusedServerPid 只用于日志展示，故意不纳入清理清单。
  void reusedServerPid;
  return [...new Set(pids)];
}

module.exports = { pidsToKill };
