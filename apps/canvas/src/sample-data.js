// sample-data.js —— 《尘镜归墟》演示数据（独立样例，不依赖外部文件）
export const CAST = ['沈砚', '苏泠'];

export const STORYBOARD = {
  source: '尘镜归墟 · 演示',
  episodes: [
    {
      ep: 'E01',
      segments: [
        { id: 'E01-01', sceneName: '渡口栈桥（浓雾清晨）', seconds: 10, characters: ['沈砚'], cuts: [{}, {}] },
        { id: 'E01-02', sceneName: '茶摊问讯', seconds: 10, characters: ['沈砚', '苏泠'], cuts: [{}, {}, {}] },
        { id: 'E01-03', sceneName: '河石现纹', seconds: 10, characters: ['沈砚'], cuts: [{}, {}] },
        { id: 'E01-04', sceneName: '追影入巷', seconds: 10, characters: ['苏泠'], cuts: [{}, {}] },
      ],
    },
    {
      ep: 'E02',
      segments: [
        { id: 'E02-01', sceneName: '镜中归墟', seconds: 10, characters: ['沈砚', '苏泠'], cuts: [{}, {}, {}] },
        { id: 'E02-02', sceneName: '玉坠示警', seconds: 10, characters: ['苏泠'], cuts: [{}, {}] },
      ],
    },
  ],
};
