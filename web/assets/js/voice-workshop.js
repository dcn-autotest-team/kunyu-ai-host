// Same-origin design and local editing. Neither operation changes the live programme.
(() => {
    'use strict';
    const byId = id => document.getElementById(id);
    const design = byId('designDialog');
    const narration = byId('narrationDialog');
    const results = byId('designResults');
    const message = (dialog, text) => { dialog.querySelector('[role=status]').textContent = text; };
    const error = (dialog, e) => message(dialog, e.name === 'AbortError' ? '已取消' : e.message);
    for (const dialog of [design, narration]) {
        dialog.querySelector('[data-close]').onclick = () => dialog.close();
        dialog.onclose = () => dialog.querySelectorAll('audio').forEach(a => a.pause());
    }
    byId('openVoiceDesign').onclick = () => {
        const saved = byId('designSaved');
        const recipes = (currentVoices.uploaded_voices || []).filter(v => v?.speaker_description && v.ref_text &&
            v.speaker_description.length <= 80 && v.ref_text.length <= 140);
        saved.replaceChildren(new Option('选择已有音色…',''));
        recipes.forEach((v,i) => saved.add(new Option(v.name, String(i))));
        byId('designSavedLabel').hidden = !recipes.length;
        saved.onchange = () => {
            const recipe = recipes[saved.value];
            if (!recipe) return;
            byId('designPrompt').value = recipe.speaker_description;
            byId('designText').value = recipe.ref_text;
            message(design, '已载入描述和原文，请核对语言。重新设计会生成不同的声音。');
        };
        design.showModal();
    };
    for (const option of byId('synthLanguage').options) {
        if (option.value !== 'Auto') byId('designLanguage').add(new Option(option.text, option.value));
    }
    byId('designPresets').onclick = event => {
        if (event.target.dataset.description) byId('designPrompt').value = event.target.dataset.description;
    };

    function addSample(recipe, blob) {
        const row = document.createElement('section');
        row.innerHTML = '<small></small><audio controls></audio><div class="d-flex gap-3 align-items-center">' +
            '<button type="button" class="btn btn-outline-custom">验收并入库</button><a download="样音.wav">下载样音</a>' +
            '<button type="button" class="btn btn-link">复用配方</button></div>';
        row.querySelector('small').textContent = recipe.description + ' · ' + recipe.text;
        const url = URL.createObjectURL(blob);
        row.querySelector('a').href = row.querySelector('audio').src = url;
        row.querySelector('audio').onplay = () => {
            for (const audio of results.querySelectorAll('audio')) if (audio.src !== url) audio.pause();
        };
        row.querySelector('.btn-link').onclick = () => {
            byId('designPrompt').value = recipe.description;
            byId('designLanguage').value = recipe.language;
            byId('designText').value = recipe.text;
            byId('designPrompt').focus();
        };
        row.querySelector('button').onclick = async () => {
            if (cloneState.uploading || cloneState.gate.loading) return message(design, '请等待当前音色操作完成');
            if ((cloneState.file || byId('cloneName').value) && !await confirmAction('替换未保存的克隆草稿', '将使用选中的设计样音和试读原文。', '替换草稿')) return;
            design.close();
            resetCloneFormFields();
            resetCloneStudio();
            openCloneDialog();
            byId('cloneDescription').value = recipe.description;
            onCloneDescInput();
            setCloneSampleFile(new File([blob], '设计样音.wav', {type:'audio/wav'}), 'design', recipe.text);
        };
        results.prepend(row);
        if (results.children.length > 3) {
            const old = results.lastElementChild;
            old.querySelector('audio').pause();
            URL.revokeObjectURL(old.querySelector('audio').src);
            old.remove();
        }
    }

    byId('designForm').onsubmit = async event => {
        event.preventDefault();
        const submit = event.currentTarget.querySelector('[type=submit]');
        if (submit.disabled) return;
        if (isMeetingTtsBusy()) return message(design, '会议中已暂停生成');
        const recipe = {description: byId('designPrompt').value.trim(),
            language: byId('designLanguage').value, text: byId('designText').value.trim()};
        submit.disabled = true;
        const started = performance.now();
        message(design, '正在生成样音，首次使用需加载模型…');
        const timer = setInterval(() => {
            const seconds = Math.floor((performance.now() - started) / 1000);
            message(design, '正在生成样音 · 已用 ' + seconds + ' 秒，可关闭窗口稍后回来试听');
        }, 1000);
        try {
            const response = await fetch('./api/tts/design', {method:'POST', headers:stageCoverHeaders(true),
                body:JSON.stringify(recipe), signal:AbortSignal.timeout(250000)});
            if (!response.ok) throw new Error((await response.text()).slice(0,180));
            if (!response.headers.get('content-type')?.startsWith('audio/wav')) throw new Error('未收到 WAV 样音');
            addSample(recipe, await response.blob());
            message(design, '已生成。可继续调整描述对比，关闭窗口后本页保留最近三次。');
        } catch (e) { error(design, e); }
        finally { clearInterval(timer); submit.disabled = false; }
    };

    const narrator = byId('narrator');
    byId('openNarration').onclick = () => {
        const voices = byId('synthVoice');
        narrator.replaceChildren(...Array.from(voices.children, item => item.cloneNode(true)));
        narrator.value = voices.value;
        narration.showModal();
        if (!narrator.options.length) message(narration, '请先连接音色库');
    };
    const text = byId('narrationText');
    byId('narrationFile').onchange = async event => {
        const file = event.target.files[0];
        if (!file) return;
        try {
            if (file.size > 24000) throw new Error('文件太大，请按章节导入');
            const content = await file.text();
            if (content.length > text.maxLength || content.includes('\uFFFD')) throw new Error('请导入 6000 字以内的 UTF-8 文件');
            text.value = content;
        } catch (e) { text.value = ''; error(narration, e); }
    };

    function parse(input) {
        const value = input.trim().replace(/\r\n?/g, '\n');
        if (!value) throw new Error('请填写正文或字幕');
        if (!value.includes('-->')) {
            const parts = [];
            for (const line of value.split(/\n+/)) {
                let part = '';
                for (const sentence of line.split(/(?<=[。！？.!?])/u)) {
                    if (part.length + sentence.length > 180 && part.trim()) { parts.push({text:part.trim()}); part = ''; }
                    part += sentence;
                    while (part.length > 180) {
                        const chunk = Array.from(part).slice(0, 160).join('');
                        if (chunk.trim()) parts.push({text:chunk.trim()});
                        part = part.slice(chunk.length);
                    }
                }
                if (part.trim()) parts.push({text:part.trim()});
            }
            return parts;
        }
        const time = stamp => {
            const [h,m,s,ms] = stamp.split(/[:,.]/).map(Number);
            return h*3600 + m*60 + s + ms/1000;
        };
        let last = 0;
        return value.split(/\n[ \t]*\n+/).map((block,i) => {
            const match = block.trim().match(/^(?:\d+\n)?(\d\d:[0-5]\d:[0-5]\d[,.]\d{3})\s*-->\s*(\d\d:[0-5]\d:[0-5]\d[,.]\d{3})\n([\s\S]+)$/);
            if (!match) throw new Error('第 ' + (i+1) + ' 条字幕格式错误');
            const start = time(match[1]), end = time(match[2]);
            if (start < last || end <= start || end > 600 || match[3].length > 180)
                throw new Error('请检查第 ' + (i+1) + ' 条字幕的重叠、时长或字数');
            last = end;
            return {start, end, text:match[3].replace(/\n/g,' ')};
        });
    }

    const player = narration.querySelector('audio');
    const download = narration.querySelector('a');
    let rendering = false;
    narration.addEventListener('close', () => { rendering = false; });
    byId('narrationForm').onsubmit = async event => {
        event.preventDefault();
        const submit = event.currentTarget.querySelector('[type=submit]');
        if (submit.disabled) return;
        const voice = narrator.value, base = getBaseUrl();
        if (!voice || !base) return message(narration, '请连接音色库并选择音色');
        if (isManagementTtsBusy()) return message(narration, '会议或合成正在进行，请稍后重试');
        rendering = submit.disabled = true;
        player.pause();
        if (player.src) URL.revokeObjectURL(player.src);
        player.hidden = download.hidden = true;
        try {
            const parts = parse(text.value);
            if (!parts.length || parts.length > 120) throw new Error('每章支持 1–120 段');
            const decoder = new OfflineAudioContext(1, 1, 24000);
            // Encode each segment once. A long chapter never needs a full float mix.
            const chunks = [];
            let frames = 0;
            function padTo(target) {
                if (target > frames) {
                    chunks.push(new Uint8Array((target - frames) * 2));
                    frames = target;
                }
            }
            for (const [i,part] of parts.entries()) {
                if (!rendering) throw new Error('已停止配音');
                if (isManagementTtsBusy()) throw new Error('会议或验收开始，已停止配音');
                message(narration, '合成中 ' + (i+1) + ' / ' + parts.length + '，关闭后停止后续段落');
                const body = {voice, input:part.text, language:'Auto', task_type:'Base', response_format:'wav'};
                const blob = await ttsSpeechFetch(base+'/v1/audio/speech', {
                    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
                }, 'narration|'+base+'|'+voice+'|'+i+'|'+part.text, 120000);
                const buffer = await decoder.decodeAudioData(await blob.arrayBuffer());
                if (!rendering) throw new Error('已停止配音');
                const start = part.start == null ? frames + (i ? 10800 : 0) : Math.round(part.start * 24000);
                const end = start + buffer.length;
                if (part.end != null && end > Math.round(part.end * 24000))
                    throw new Error('第 ' + (i+1) + ' 条配音超出字幕时间，请缩短该句或延长时间，未截断音频');
                if (end > 600 * 24000) throw new Error('超过 10 分钟，请分章生成');
                padTo(start);
                chunks.push(exportCloneWav(buffer, 0, buffer.duration, 'part').slice(44));
                frames = end;
                if (part.end != null) padTo(Math.round(part.end * 24000));
            }
            const duration = frames / 24000;
            const wav = new Blob([monoWavHeader(24000, frames), ...chunks], {type:'audio/wav'});
            player.src = download.href = URL.createObjectURL(wav);
            player.hidden = download.hidden = false;
            message(narration, '已合成 ' + parts.length + ' 段，共 ' + duration.toFixed(1) + ' 秒');
        } catch (e) { error(narration, e); }
        finally { rendering = submit.disabled = false; }
    };
})();
