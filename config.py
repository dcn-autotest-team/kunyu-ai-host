###############################################################################
#  配置解析 — CLI 参数 + YAML 配置
###############################################################################

import argparse
import json
import os

try:
    import yaml
    _has_yaml = True
except ImportError:
    _has_yaml = False


def str_or_int(value):
    """尝试转换为 int，失败则返回 str"""
    try:
        return int(value)
    except ValueError:
        return value


def _yaml_to_args(yaml_cfg):
    """将 YAML 字典中的 key 转换为 argparse 兼容的 `--key` 形式。

    argparse 的 dest 默认规则：`--model` → `model`，`--push-url` → `push_url`。
    此函数同时支持两种 key 写法：
      - model / batch_size          → 直接透传
      - model-name / batch-size    → 转换为 model_name / batch_size
    """
    result = {}
    for k, v in yaml_cfg.items():
        dest = k.replace('-', '_')
        result[dest] = v
    return result


def parse_args():
    """解析命令行参数，支持 YAML 配置文件覆盖默认值。

    优先级：CLI 参数 > YAML 配置文件 > add_argument(default=...)
    """
    parser = argparse.ArgumentParser(description="LiveTalking Digital Human Server")

    # ─── 配置文件 ──────────────────────────────────────────────────────
    parser.add_argument('--config', '-c', type=str, default='config.yaml',
                        help='YAML 配置文件路径（设为空字符串可跳过）')

    # ─── 音频 ──────────────────────────────────────────────────────────
    parser.add_argument('--fps', type=int, default=25, help="video fps, must be 25")
    parser.add_argument('-l', type=int, default=10)
    parser.add_argument('-m', type=int, default=8)
    parser.add_argument('-r', type=int, default=10)

    # ─── 画面 ──────────────────────────────────────────────────────────
    # parser.add_argument('--W', type=int, default=450, help="GUI width")
    # parser.add_argument('--H', type=int, default=450, help="GUI height")

    # ─── 数字人模型 ────────────────────────────────────────────────────
    parser.add_argument('--model', type=str, default='wav2lip',
                        help="avatar model: musetalk/wav2lip/ultralight/remote_m150")
    parser.add_argument('--avatar_id', type=str, default='wav2lip256_avatar1',
                        help="avatar id in data/avatars")
    # 远程渲染（--model remote_m150）：MuseTalk 推理在 150，本机只推轨
    parser.add_argument('--render_url', type=str, default='',
                        help='remote render service, e.g. http://192.168.41.150:18830')
    parser.add_argument('--batch_size', type=int, default=16, help="infer batch")
    parser.add_argument('--modelres', type=int, default=192)
    parser.add_argument('--modelfile', type=str, default='')

    # ─── 自定义动作和多形象 ────────────────────────────────────────────
    parser.add_argument('--customvideo_config', type=str, default='',
                        help="custom action json")

    # ─── TTS ───────────────────────────────────────────────────────────
    parser.add_argument('--tts', type=str, default='edgetts',
                        help="tts plugin: edgetts/sensetime/gpt-sovits/xtts/tencent/doubao/azuretts/qwentts/omnitts")
    parser.add_argument('--REF_FILE', type=str, default="zh-CN-YunxiaNeural",
                        help="参考文件名或语音模型ID")
    parser.add_argument('--REF_TEXT', type=str, default=None)
    parser.add_argument('--TTS_SERVER', type=str, default='http://127.0.0.1:9880')
    # vLLM Omni TTS (--tts omnitts)：Qwen3-TTS 的 Base 权重不支持 CustomVoice，
    # 必须显式用 Base + 已注册音色（POST /v1/audio/voices 注册，合成时 voice=<name>）
    parser.add_argument('--omni_tts_task_type', type=str, default='Base',
                        help='vLLM Omni TTS task type: CustomVoice / VoiceDesign / Base(clone)')
    parser.add_argument('--omni_tts_language', type=str, default='Auto')
    parser.add_argument('--omni_tts_format', type=str, default='wav')
    parser.add_argument('--omni_tts_src_sr', type=int, default=24000)
    # 预缓冲秒数：>0 时先攒够该时长音频再连续送帧（0 = 原流式，不缓冲）
    parser.add_argument('--omni_tts_prebuffer_sec', type=float, default=0.0)
    # 首个 codec chunk 帧数：>0 时随 /v1/audio/speech 请求下发（0 = 不传）
    parser.add_argument('--omni_tts_initial_codec_chunk_frames', type=int, default=0)

    # ─── LLM ──────────────────────────────────────────────────────────
    parser.add_argument('--llm_provider', type=str, default='dashscope',
                        help="llm provider: dashscope/orcarouter/magpie")
    parser.add_argument('--llm_model', type=str, default='',
                        help="llm model override, empty = provider default (qwen-plus / orcarouter/auto)")

    # ─── 传输 ─────────────────────────────────────────────────────────
    parser.add_argument('--transport', type=str, default='webrtc',
                        help="output: rtcpush/webrtc/rtmp/virtualcam")
    # STUN 默认关闭（空）：内网/localhost 用 host candidate 即可直连。
    # 公网/跨 NAT 访问时显式传 --stun stun:host:port 或 config.yaml 的 stun。
    # 空值不再让 aiortc 在 offer/answer 阶段等待不可达的 STUN。
    parser.add_argument('--stun', type=str, default='',
                        help="stun server url (empty = disabled; opt-in for cross-NAT)")
    parser.add_argument('--push_url', type=str,
                        default='http://localhost:1985/rtc/v1/whip/?app=live&stream=livestream')
    parser.add_argument('--max_session', type=int, default=5)
    parser.add_argument('--listenport', type=int, default=8010,
                        help="web listen port")
    # 浏览器采集要求安全上下文（HTTPS 或 localhost）：150 部署时提供证书
    parser.add_argument('--ssl_cert', type=str, default='',
                        help="TLS certificate path (enables HTTPS when set with ssl_key)")
    parser.add_argument('--ssl_key', type=str, default='',
                        help="TLS private key path")

    # ─── 虚拟摄像头 ───────────────────────────────────────────────────
    parser.add_argument('--audio_output_device', type=int, default=None,
                        help="音频输出设备索引（None=系统默认，仅用于 --transport=virtualcam）。使用 python list_audio_devices.py 查看所有设备")

    # ─── 数据目录 ─────────────────────────────────────────────────────
    # app.py 用 getattr(opt,'data_path','./data') 定位 admin.db 与形象目录。
    # 声明成已知参数（而不是依赖 YAML 透传），YAML 写成 null/空时归一化成默认值，
    # 否则 os.path.join(None,...) 会在启动时抛 TypeError。
    parser.add_argument('--data_path', type=str, default='./data',
                        help="数据目录（admin.db、avatars 等），默认 ./data")

    # ─── 加载 YAML 配置文件 ────────────────────────────────────────────
    if _has_yaml:
        # 先用 parser 的已知参数做一次临时解析，只拿 --config 的值
        tmp_opt, _ = parser.parse_known_args()
        config_path = tmp_opt.config
        if config_path and os.path.exists(config_path):
            with open(config_path, 'r', encoding='utf-8') as f:
                yaml_cfg = yaml.safe_load(f)
            if yaml_cfg and isinstance(yaml_cfg, dict):
                yaml_defaults = _yaml_to_args(yaml_cfg)
                # 只接受 argparse 已知的 dest：拼错/未知的键会被 set_defaults 静默
                # 写进 namespace，让配置“看着改过了其实没生效”。这里过滤并告警，
                # 让运维能立刻发现拼写错误（例如 REF_FlLE、batchsize）。
                known = {action.dest for action in parser._actions}
                unknown = {k: v for k, v in yaml_defaults.items() if k not in known}
                if unknown:
                    print("[config] 忽略 YAML 中无法识别的键: %s"
                          % ", ".join(sorted(unknown)))
                yaml_defaults = {k: v for k, v in yaml_defaults.items()
                                 if k in known}
                parser.set_defaults(**yaml_defaults)
    else:
        print("[config] PyYAML 未安装，跳过 YAML 配置文件加载。"
              "安装: pip install pyyaml")

    # ─── 正式解析 CLI 参数 ─────────────────────────────────────────────
    opt = parser.parse_args()

    # ─── 后处理 ────────────────────────────────────────────────────────
    # data_path 若被 YAML 写成 null/空串，归一化回默认值，避免
    # os.path.join(None, ...) 在启动时抛 TypeError。
    if not getattr(opt, 'data_path', None):
        opt.data_path = './data'
    opt.customopt = []
    if opt.customvideo_config:
        with open(opt.customvideo_config, 'r') as f:
            opt.customopt = json.load(f)

    return opt
