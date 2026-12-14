#include <jni.h>
#include <algorithm>
#include <string>
#include <vector>
#include "whisper.h"

extern "C" JNIEXPORT jlong JNICALL
Java_com_minialexa_voice_WhisperEngine_openModel(JNIEnv *env, jobject, jstring path) {
    const char *filename = env->GetStringUTFChars(path, nullptr);
    if (!filename) return 0;
    whisper_context_params settings = whisper_context_default_params();
    settings.use_gpu = false;
    auto *context = whisper_init_from_file_with_params(filename, settings);
    env->ReleaseStringUTFChars(path, filename);
    return reinterpret_cast<jlong>(context);
}

extern "C" JNIEXPORT jbyteArray JNICALL
Java_com_minialexa_voice_WhisperEngine_decodeAudio(
        JNIEnv *env, jobject, jlong handle, jshortArray input, jbyteArray prompt) {
    auto *context = reinterpret_cast<whisper_context *>(handle);
    if (!context) return nullptr;
    const auto size = env->GetArrayLength(input);
    std::vector<jshort> pcm(size);
    env->GetShortArrayRegion(input, 0, size, pcm.data());
    std::vector<float> normalized(size);
    std::transform(pcm.begin(), pcm.end(), normalized.begin(), [](jshort value) {
        return value / 32768.0f;
    });
    std::string continuity(env->GetArrayLength(prompt), '\0');
    env->GetByteArrayRegion(prompt, 0, continuity.size(), reinterpret_cast<jbyte *>(continuity.data()));

    whisper_full_params params = whisper_full_default_params(WHISPER_SAMPLING_GREEDY);
    params.print_progress = false;
    params.print_realtime = false;
    params.print_timestamps = false;
    params.no_timestamps = true;
    params.no_context = true;
    params.single_segment = continuity.empty();
    params.suppress_blank = true;
    params.n_threads = 4;
    params.language = (!continuity.empty() && whisper_is_multilingual(context)) ? "auto" : "en";
    params.initial_prompt = continuity.empty() ? nullptr : continuity.c_str();
    if (whisper_full(context, params, normalized.data(), size) != 0) return nullptr;

    std::string output;
    for (int index = 0; index < whisper_full_n_segments(context); ++index) {
        output += whisper_full_get_segment_text(context, index);
    }
    auto bytes = env->NewByteArray(output.size());
    if (bytes) env->SetByteArrayRegion(bytes, 0, output.size(), reinterpret_cast<const jbyte *>(output.data()));
    return bytes;
}

extern "C" JNIEXPORT void JNICALL
Java_com_minialexa_voice_WhisperEngine_closeModel(JNIEnv *, jobject, jlong handle) {
    if (handle) whisper_free(reinterpret_cast<whisper_context *>(handle));
}
