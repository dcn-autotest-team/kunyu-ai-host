// API 封面路径以应用根为准；显示时跟随当前页面目录，兼容反代前缀。
function stageCoverUrl(path) {
    return path.replace(/^\/(?=(?:assets|api)\/)/, './');
}

// 播控只传图片编号，不传任意 URL 或仅当前标签页可读的 blob URL。
function stageCoverAsset(id) {
    if (typeof id !== 'string') return '';
    if (/^builtin-[1-3]$/.test(id)) return './assets/templates/stage-covers/cover-' + id.slice(-1) + '.webp';
    if (/^[0-9a-f]{32}\.webp$/.test(id)) return './api/stage/covers/file/' + id;
    return '';
}
