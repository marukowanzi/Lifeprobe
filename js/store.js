/**
 * 极简持久层：昵称 + 标本收藏
 * 现在全部落 localStorage。要接真后端时，只需把 read/write/sync 换成 API 调用，
 * 上层调用方式不变（见 README 的「接后端」一节）。
 */

const KEY = 'lifeprobe.v1';

/** 生态空间里预置的「别人的收藏」——用来撑起数字空间的人气 */
const SEED = [
  { id: 's1', owner: 'Lantern', name: 'July',    species: 'Indian Moon Moth', latin: 'Actias selene',      date: '2026-10-24', x: -0.62, y: 0.34, z: -0.4 },
  { id: 's2', owner: 'Ash',     name: 'Grainfull', species: 'Blue-spotted Crow', latin: 'Euploea midamus',    date: '2026-11-02', x: 0.58,  y: -0.22, z: 0.3 },
  { id: 's3', owner: 'Momo',    name: 'Red Bean', species: 'Common Rose',      latin: 'Pachliopta aristolochiae', date: '2026-11-08', x: 0.24, y: 0.62, z: -0.6 },
  { id: 's4', owner: 'Woody',   name: 'Moss',     species: 'Chinese Luna Moth', latin: 'Actias ningpoana',   date: '2026-11-11', x: -0.42, y: -0.5, z: 0.5 }
];

function read() {
  try {
    const raw = localStorage.getItem(KEY);
    if (!raw) return { me: null, specimens: [] };
    const d = JSON.parse(raw);
    return { me: d.me || null, specimens: Array.isArray(d.specimens) ? d.specimens : [] };
  } catch (e) {
    return { me: null, specimens: [] };
  }
}

function write(data) {
  try { localStorage.setItem(KEY, JSON.stringify(data)); } catch (e) { /* 隐身模式忽略 */ }
}

export const store = {
  get me() { return read().me; },

  login(name) {
    const d = read();
    d.me = { name: String(name).trim().slice(0, 12), since: new Date().toISOString().slice(0, 10) };
    write(d);
    return d.me;
  },

  logout() {
    const d = read();
    d.me = null;
    write(d);
  },

  /** 回放 / 占位演示：本地收藏只留这一轮的标本，新的一轮覆盖上一轮，
      所以演示进来编号永远从 1 号起。真实生成的记录（replay === false）不动，
      早先没打 replay 标记的旧记录按演示数据一并清掉。 */
  dropDemoSpecimens() {
    const d = read();
    d.specimens = d.specimens.filter((s) => s.replay === false);
    write(d);
  },

  add(specimen) {
    const d = read();
    const item = {
      id: 'm' + Date.now().toString(36),
      owner: d.me ? d.me.name : 'Anonymous',
      mine: true,
      date: new Date().toISOString().slice(0, 10),
      ...specimen
    };
    d.specimens.unshift(item);
    write(d);
    return item;
  },

  mine() {
    const d = read();
    // 登录前收藏的标本，登录后自动挂到当前昵称下
    return d.specimens.map((s, i) => ({
      ...s,
      mine: true,
      owner: d.me ? d.me.name : s.owner,
      x: 0, y: 0.06, z: 0, index: i
    }));
  },

  /** 生态空间里的全部标本：别人的 + 我的 */
  garden() {
    const mine = this.mine().map((s, i) => ({
      ...s,
      // 我的标本围绕中心摆开，第一个就在正中间
      x: i === 0 ? 0 : Math.cos(i * 2.1) * 0.55,
      y: i === 0 ? 0.02 : Math.sin(i * 1.7) * 0.34,
      z: i === 0 ? 0 : Math.sin(i * 2.1) * 0.3
    }));
    return { mine, others: SEED.map(s => ({ ...s, mine: false })) };
  }
};
