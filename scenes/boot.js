// 启动：在所有图板都注册完之后才暴露 drawAt 并画首帧。
// 这一文件必须最后内联（talk_render_html.scene_files() 里固定追加在末尾）。
window.drawAt = drawAt;
drawAt(0);
window.__ready = true;
