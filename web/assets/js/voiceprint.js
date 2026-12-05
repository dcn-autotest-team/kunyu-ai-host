/**
 * 浏览器端 CAM++ 声纹引擎（鲲语会议说话人识别）
 *
 * 输入：16 kHz 单声道 Float32 PCM（[-1, 1]）
 * 模型：/assets/models/campplus_cn_common.onnx
 *       输入 feats [1, 帧数, 80]（Kaldi 兼容 FBank），输出 embedding [1, 192]
 *
 * FBank 参数与 CAM++ 训练一致：25ms/10ms、povey 窗、预加重 0.97、
 * 80 mel（20–8000Hz）、log、实例级 CMN。实现参考 AudioClaw
 * （senseaudio-meeting-mvp）的 voiceprint-engine.js，按其文档参数重写。
 *
 * ORT 使用本地 vendored onnxruntime-web（不依赖 CDN），单线程 wasm。
 * 纯函数 computeFbank / l2normalize / cosineSimilarity 可在 Node 中测试。
 */
(function (root, factory) {
    if (typeof module === 'object' && module.exports) module.exports = factory(root);
    else root.KunyuVoiceprint = factory(root);
})(typeof globalThis !== 'undefined' ? globalThis : this, function (root) {
    'use strict';

    var SAMPLE_RATE = 16000;
    var FRAME_LENGTH = 400;   // 25ms
    var FRAME_SHIFT = 160;    // 10ms
    var NUM_MEL_BINS = 80;
    var FFT_SIZE = 512;
    var PREEMPH = 0.97;
    var LOW_FREQ = 20;
    var HIGH_FREQ = SAMPLE_RATE / 2;
    var EPSILON = 1.1920929e-7;

    var ORT_JS = '/assets/vendor/ort/ort.min.js';
    var ORT_WASM_DIR = '/assets/vendor/ort/';
    var MODEL_URL = '/assets/models/campplus_cn_common.onnx';

    var ortPromise = null;
    var sessionPromise = null;

    // ---- povey 窗（Kaldi 默认）----
    var poveyWindow = (function () {
        var w = new Float32Array(FRAME_LENGTH);
        for (var i = 0; i < FRAME_LENGTH; i++) {
            var a = (2 * Math.PI * i) / (FRAME_LENGTH - 1);
            w[i] = Math.pow(0.5 - 0.5 * Math.cos(a), 0.85);
        }
        return w;
    })();

    function hzToMel(hz) { return 1127.0 * Math.log(1.0 + hz / 700.0); }
    function melToHz(mel) { return 700.0 * (Math.exp(mel / 1127.0) - 1.0); }

    // 80 个三角滤波器，作用于功率谱 bin
    var melBanks = (function () {
        var numFftBins = FFT_SIZE / 2 + 1;
        var melLow = hzToMel(LOW_FREQ);
        var melHigh = hzToMel(HIGH_FREQ);
        var melStep = (melHigh - melLow) / (NUM_MEL_BINS + 1);
        var binHz = SAMPLE_RATE / FFT_SIZE;
        var banks = [];
        for (var m = 0; m < NUM_MEL_BINS; m++) {
            var leftHz = melToHz(melLow + m * melStep);
            var centerHz = melToHz(melLow + (m + 1) * melStep);
            var rightHz = melToHz(melLow + (m + 2) * melStep);
            var start = -1;
            var weights = [];
            for (var bin = 0; bin < numFftBins; bin++) {
                var hz = bin * binHz;
                var w = 0;
                if (hz > leftHz && hz < rightHz) {
                    w = hz <= centerHz
                        ? (hz - leftHz) / (centerHz - leftHz)
                        : (rightHz - hz) / (rightHz - centerHz);
                }
                if (w > 0) {
                    if (start < 0) start = bin;
                    weights.push(w);
                } else if (start >= 0 && hz >= rightHz) {
                    break;
                }
            }
            banks.push({ start: start < 0 ? 0 : start, weights: weights });
        }
        return banks;
    })();

    // 实数 FFT（Cooley-Tukey，FFT_SIZE=512）
    function fftPowerSpectrum(frame) {
        var n = FFT_SIZE;
        var re = new Float32Array(n);
        var im = new Float32Array(n);
        re.set(frame);
        for (var i = 1, j = 0; i < n; i++) {
            var bit = n >> 1;
            for (; j & bit; bit >>= 1) j ^= bit;
            j ^= bit;
            if (i < j) {
                var tr = re[i]; re[i] = re[j]; re[j] = tr;
                var ti = im[i]; im[i] = im[j]; im[j] = ti;
            }
        }
        for (var len = 2; len <= n; len <<= 1) {
            var ang = (-2 * Math.PI) / len;
            var wpr = Math.cos(ang);
            var wpi = Math.sin(ang);
            for (var start = 0; start < n; start += len) {
                var wr = 1, wi = 0;
                for (var k = 0; k < len / 2; k++) {
                    var a = start + k;
                    var b = a + len / 2;
                    var tr2 = wr * re[b] - wi * im[b];
                    var ti2 = wr * im[b] + wi * re[b];
                    re[b] = re[a] - tr2; im[b] = im[a] - ti2;
                    re[a] += tr2; im[a] += ti2;
                    var nwr = wr * wpr - wi * wpi;
                    wi = wr * wpi + wi * wpr; wr = nwr;
                }
            }
        }
        var half = n / 2 + 1;
        var power = new Float32Array(half);
        for (var p = 0; p < half; p++) power[p] = re[p] * re[p] + im[p] * im[p];
        return power;
    }

    // PCM(Float32, [-1,1], 16k) -> FBank [帧数, 80]，含实例级 CMN
    function computeFbank(pcm) {
        if (!pcm || pcm.length < FRAME_LENGTH) return new Float32Array(0);
        var numFrames = 1 + Math.floor((pcm.length - FRAME_LENGTH) / FRAME_SHIFT);
        var feats = new Float32Array(numFrames * NUM_MEL_BINS);
        var frame = new Float32Array(FRAME_LENGTH);

        for (var t = 0; t < numFrames; t++) {
            var offset = t * FRAME_SHIFT;
            for (var i = 0; i < FRAME_LENGTH; i++) frame[i] = pcm[offset + i] * 32768;
            var mean = 0;
            for (var m = 0; m < FRAME_LENGTH; m++) mean += frame[m];
            mean /= FRAME_LENGTH;
            for (var m2 = 0; m2 < FRAME_LENGTH; m2++) frame[m2] -= mean;
            for (var p = FRAME_LENGTH - 1; p > 0; p--) frame[p] -= PREEMPH * frame[p - 1];
            frame[0] -= PREEMPH * frame[0];
            for (var w = 0; w < FRAME_LENGTH; w++) frame[w] *= poveyWindow[w];

            var power = fftPowerSpectrum(frame);
            for (var b = 0; b < NUM_MEL_BINS; b++) {
                var bank = melBanks[b];
                var acc = 0;
                for (var k = 0; k < bank.weights.length; k++) {
                    acc += bank.weights[k] * power[bank.start + k];
                }
                feats[t * NUM_MEL_BINS + b] = Math.log(Math.max(acc, EPSILON));
            }
        }

        for (var d = 0; d < NUM_MEL_BINS; d++) {
            var mu = 0;
            for (var tt = 0; tt < numFrames; tt++) mu += feats[tt * NUM_MEL_BINS + d];
            mu /= numFrames;
            for (var t2 = 0; t2 < numFrames; t2++) feats[t2 * NUM_MEL_BINS + d] -= mu;
        }
        return feats;
    }

    function l2normalize(v) {
        var s = 0;
        for (var i = 0; i < v.length; i++) s += v[i] * v[i];
        var norm = Math.sqrt(s) || 1;
        var out = new Float32Array(v.length);
        for (var j = 0; j < v.length; j++) out[j] = v[j] / norm;
        return out;
    }

    function cosineSimilarity(a, b) {
        var dot = 0;
        var n = Math.min(a.length, b.length);
        for (var i = 0; i < n; i++) dot += a[i] * b[i];
        return dot;
    }

    function averageEmbeddings(list) {
        if (!list.length) return null;
        var dim = list[0].length;
        var acc = new Float32Array(dim);
        for (var i = 0; i < list.length; i++) {
            for (var d = 0; d < dim; d++) acc[d] += list[i][d];
        }
        for (var d2 = 0; d2 < dim; d2++) acc[d2] /= list.length;
        return l2normalize(acc);
    }

    function loadOrt() {
        if (ortPromise) return ortPromise;
        ortPromise = new Promise(function (resolve, reject) {
            if (root.ort) return resolve(root.ort);
            var s = document.createElement('script');
            s.src = ORT_JS;
            s.onload = function () {
                if (!root.ort) return reject(new Error('onnxruntime-web 未加载'));
                resolve(root.ort);
            };
            s.onerror = function () { reject(new Error('onnxruntime-web 加载失败')); };
            document.head.appendChild(s);
        }).catch(function (err) {
            ortPromise = null;
            throw err;
        });
        return ortPromise;
    }

    function init(modelUrl) {
        if (sessionPromise) return sessionPromise;
        sessionPromise = loadOrt().then(function (ort) {
            ort.env.wasm.wasmPaths = ORT_WASM_DIR;
            // 单线程 wasm：不需要 COOP/COEP，也不会在普通 HTTPS 页面里卡住
            ort.env.wasm.numThreads = 1;
            ort.env.wasm.proxy = false;
            return ort.InferenceSession.create(modelUrl || MODEL_URL, {
                executionProviders: ['wasm'],
                graphOptimizationLevel: 'all',
            });
        }).catch(function (err) {
            sessionPromise = null;
            throw err;
        });
        return sessionPromise;
    }

    function extractEmbedding(pcm) {
        return init().then(function (session) {
            var feats = computeFbank(pcm);
            var frames = feats.length / NUM_MEL_BINS;
            if (frames < 10) return null;
            var ort = root.ort;
            var tensor = new ort.Tensor('float32', feats, [1, frames, NUM_MEL_BINS]);
            // 不同导出的 CAM++ 输入/输出名不同：feats/embedding 或 x/embedding
            var inputName = (session.inputNames && session.inputNames[0]) || 'feats';
            var outputName = (session.outputNames && session.outputNames[0]) || 'embedding';
            var feeds = {};
            feeds[inputName] = tensor;
            return session.run(feeds).then(function (out) {
                var result = out[outputName] || out.embedding || out[Object.keys(out)[0]];
                var emb = result && result.data;
                if (!emb || emb.length !== 192) return null;
                return l2normalize(Float32Array.from(emb));
            });
        });
    }

    async function extractAveragedEmbedding(pcm, options) {
        var opts = options || {};
        var winLen = Math.round(SAMPLE_RATE * (opts.winSec || 3));
        var hop = Math.max(1, Math.floor(SAMPLE_RATE * (opts.hopSec || 1.5)));
        var embs = [];
        // 串行跑 ONNX：同一 session 并发 run 会放大 wasm 内存并可能让页面崩溃
        for (var start = 0; start + winLen <= pcm.length; start += hop) {
            try {
                var e = await extractEmbedding(pcm.subarray(start, start + winLen));
                if (e) embs.push(e);
            } catch (err) { /* 单个窗口失败不阻断 */ }
        }
        if (!embs.length) return extractEmbedding(pcm);
        return embs.length === 1 ? embs[0] : averageEmbeddings(embs);
    }

    function matchSpeaker(embedding, library, threshold) {
        var thr = Number.isFinite(threshold) ? threshold : 0.38;
        var best = null, bestScore = -Infinity;
        var runnerUp = null, runnerUpScore = -Infinity;
        for (var i = 0; i < (library || []).length; i++) {
            var item = library[i];
            var score = cosineSimilarity(embedding, item.embedding);
            if (score > bestScore) {
                runnerUp = best; runnerUpScore = bestScore;
                best = item; bestScore = score;
            } else if (score > runnerUpScore) {
                runnerUp = item; runnerUpScore = score;
            }
        }
        var extra = {
            runnerUpScore: Number.isFinite(runnerUpScore) ? runnerUpScore : null,
            runnerUpName: runnerUp ? runnerUp.name : null,
        };
        if (best && bestScore >= thr) {
            return { matched: true, id: best.id, name: best.name, score: bestScore, ...extra };
        }
        return { matched: false, id: null, name: '未识别', score: bestScore, nearestName: best ? best.name : null, ...extra };
    }

    return {
        SAMPLE_RATE: SAMPLE_RATE,
        NUM_MEL_BINS: NUM_MEL_BINS,
        init: init,
        computeFbank: computeFbank,
        extractEmbedding: extractEmbedding,
        extractAveragedEmbedding: extractAveragedEmbedding,
        matchSpeaker: matchSpeaker,
        l2normalize: l2normalize,
        cosineSimilarity: cosineSimilarity,
        averageEmbeddings: averageEmbeddings,
    };
});
