// API 封面路径以应用根为准；显示时跟随当前页面目录，兼容反代前缀。
function stageCoverUrl(path) {
    return path.replace(/^\/(?=(?:assets|api)\/)/, './');
}
