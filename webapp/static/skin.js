/* ══ 木鱼工作室 · 全站换肤（P162）════════════════════════════════════════
   一份脚本，两个页面共用：支路工作台（顶栏右侧）与主站（侧栏底部）。
   三条纪律：
   1) 只改 html 上的 data-skin，**不刷新页面**——页面里累积的日志、展开的详情、
      正在轮询的状态比一个配色值钱；
   2) 选择存一处（shuohao.skin），同时回写老键（lanes.skin），老页面/老脚本照样认；
   3) 换完广播事件（shuohao:skin 与 lanes:skin 都发），按固定色画的图表听这个重绘。
*/
(function () {
  var KEY = 'shuohao.skin';
  var OLD = 'lanes.skin';

  // 八套：色块按钮用「底色 + 强调色」两段渐变，扫一眼就知道换出来什么样
  var LIST = [
    { id: 'default', name: '深空 · 双层冷光 / 细网格 / 玻璃顶栏 / 渐变数字', c1: '#0a0d12', c2: '#39c2d7' },
    { id: 'console', name: '机房监视 · 全直角 / 青绿细网格 / 卡片左侧状态条 / 等宽数字', c1: '#07090c', c2: '#3ddc97' },
    { id: 'film', name: '暗房胶片 · 暖褐 / 横纹纸 / 大圆角 / 厚投影 / 衬线标题', c1: '#14100c', c2: '#e0a458' },
    { id: 'neon', name: '霓虹赛博 · 紫青双色 / 斜纹 / 只让活的东西发光', c1: '#08060f', c2: '#b17cff' },
    { id: 'paper', name: '纸上档案 · 米白浅底 / 双线顶边 / 衬线标题 / 2px 直角', c1: '#f1ece1', c2: '#8a6b3f' },
    { id: 'amber', name: '琥珀巡航 · 单色琥珀 / CRT 扫描线 / 方角', c1: '#0a0805', c2: '#f5b942' },
    { id: 'comic', name: '网点波普 · 粗描边 / 硬投影 / 网点底 / 高饱和黄', c1: '#12131a', c2: '#ffd21e' },
    { id: 'ember', name: '熔岩 · 深红底 / 底部上升火光 / 内发光 / 大圆角', c1: '#0d0705', c2: '#ff6a3d' }
  ];

  function known(id) {
    for (var i = 0; i < LIST.length; i++) { if (LIST[i].id === id) return true; }
    return false;
  }

  function stored() {
    var v = '';
    try { v = localStorage.getItem(KEY) || ''; } catch (e) { }
    if (!v) { try { v = localStorage.getItem(OLD) || ''; } catch (e) { } }
    return known(v) ? v : 'default';
  }

  function current() {
    return document.documentElement.getAttribute('data-skin') || stored();
  }

  function mark(id) {
    var bs = document.querySelectorAll('.skin-sw');
    for (var i = 0; i < bs.length; i++) {
      bs[i].classList.toggle('on', bs[i].getAttribute('data-skin') === id);
    }
  }

  function apply(id, quiet) {
    if (!known(id)) id = 'default';
    document.documentElement.setAttribute('data-skin', id);
    try { localStorage.setItem(KEY, id); } catch (e) { }
    try { localStorage.setItem(OLD, id); } catch (e) { }
    mark(id);
    if (!quiet) {
      // 两个名字都发：老代码只听 lanes:skin，新代码听 shuohao:skin
      try { document.dispatchEvent(new CustomEvent('shuohao:skin', { detail: { skin: id } })); } catch (e) { }
      try { document.dispatchEvent(new CustomEvent('lanes:skin', { detail: { skin: id } })); } catch (e) { }
    }
  }

  function mount(el) {
    if (!el) return null;
    if (!el.querySelector('.lb')) {
      var lb = document.createElement('span');
      lb.className = 'lb';
      lb.textContent = '皮肤';
      el.appendChild(lb);
    }
    if (el.querySelector('.skin-sw')) return el;
    for (var i = 0; i < LIST.length; i++) {
      (function (s) {
        var b = document.createElement('button');
        b.type = 'button';
        b.className = 'skin-sw';
        b.setAttribute('data-skin', s.id);
        b.title = s.name + '\u3000点一下就地换，不刷新页面';
        b.style.background = 'linear-gradient(135deg,' + s.c1 + ' 0 52%,' + s.c2 + ' 52% 100%)';
        b.style.color = s.c2;
        b.addEventListener('click', function (ev) {
          ev.stopPropagation();
          ev.preventDefault();
          apply(s.id);
        });
        el.appendChild(b);
      })(LIST[i]);
    }
    return el;
  }

  // 挂到哪儿：有 #skinBar 就用它（支路工作台顶栏）；
  // 没有就往侧栏底部塞一条（主站），保证两个页面都有入口、同一批按钮。
  function auto() {
    var bar = document.getElementById('skinBar');
    if (!bar) {
      var side = document.querySelector('.sidebar');
      if (side) {
        bar = document.createElement('div');
        bar.className = 'skinbar sidebar-skin';
        bar.id = 'skinBar';
        bar.title = '换皮肤：同一批内容，换材质与形制';
        side.appendChild(bar);
      }
    }
    if (bar) mount(bar);
    apply(current(), true);
  }

  window.ShuohaoSkin = {
    list: LIST, apply: apply, mount: mount, current: current, auto: auto
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', auto);
  } else {
    auto();
  }
})();
