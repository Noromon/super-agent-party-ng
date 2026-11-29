// S151：通知中心状态域（Object.assign 装配，加载顺序在宿主之后、renderer 之前）。
Object.assign(vue_data, {
    notificationsOpen: false,

    notificationItems: [],

    notificationFilter: '',

    notifLoading: false,

    // S337：在途后台移交票据（/api/bg_tasks 同步，通知按钮与待办面板移交条共用）
    bgTasksList: [],
});
