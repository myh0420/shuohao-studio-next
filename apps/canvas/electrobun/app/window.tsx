// window.tsx —— Electrobun 桌面壳（React 19）
// 复用同一份框架无关引擎 canvas-core.js，与浏览器版共享全部画布逻辑。
import React, { useEffect, useRef } from 'react';
import { createRoot } from 'react-dom/client';
import { CanvasApp, buildGraphFromStoryboard } from '../src/canvas-core.js';
import { CAST, STORYBOARD } from '../src/sample-data.js';

function Canvas() {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const app = new CanvasApp(ref.current!, {});
    const { nodes, edges } = buildGraphFromStoryboard(STORYBOARD, CAST);
    app.setGraph({ nodes, edges });
    const fit = () => app.resize();
    window.addEventListener('resize', fit);
    fit();
    return () => window.removeEventListener('resize', fit);
  }, []);
  return <canvas ref={ref} style={{ width: '100%', height: '100%', display: 'block' }} />;
}

const root = createRoot(document.getElementById('root')!);
root.render(<Canvas />);
