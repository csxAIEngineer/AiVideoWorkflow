// AiVideo 小程序入口。
// 启动先 auth.me（CONTRACT §1.4）：required===true 且未登录 → 先微信身份静默登录
// （auth.wx_login，CONTRACT §1.6），成功直接进首页；失败才回落登录页账号密码表单。
// 运行期 401 仍由 utils/rpc.js 统一清会话并跳登录页（双保险，登录页 onLoad 也会先静默）。
const config = require('./utils/config.js');
const rpcMod = require('./utils/rpc.js');
const wxlogin = require('./utils/wxlogin.js');

App({
  globalData: {
    // index 页创建前写入 { brief, aspect }，task 页 onLoad 读取后清空。
    pending: null,
    baseUrl: ''
  },

  onLaunch() {
    // 读取持久化的后端地址（默认 http://127.0.0.1:8787）。
    this.globalData.baseUrl = config.loadBaseUrl();
    // auth.me 任何环境可调（PG 未启用时 user=null、required=false，不报 503）。
    // 启动时首页可能尚未入栈，redirectTo 会失败 → 用 reLaunch 兜底。
    rpcMod.rpc('auth.me', {}).then((res) => {
      if (res && res.required === true && !res.user) {
        // 先静默登录：成功 → 直接进首页；失败 → 才跳登录页（账号密码兜底）。
        wxlogin.silentLogin().then(() => {
          wx.reLaunch({
            url: '/pages/index/index',
            fail: () => { wx.redirectTo({ url: '/pages/index/index' }); }
          });
        }).catch(() => {
          wx.reLaunch({
            url: '/pages/login/login',
            fail: () => { wx.redirectTo({ url: '/pages/login/login' }); }
          });
        });
      }
    }).catch(() => { /* 网络失败不拦截：后续请求 401 时 rpc 层会跳登录 */ });
  }
});
