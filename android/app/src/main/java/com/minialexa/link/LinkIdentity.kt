package com.minialexa.link

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import okhttp3.ConnectionSpec
import okhttp3.OkHttpClient
import okhttp3.TlsVersion
import java.net.Proxy
import java.net.Socket
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.MessageDigest
import java.security.PrivateKey
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.security.spec.ECGenParameterSpec
import java.util.Calendar
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLEngine
import javax.net.ssl.X509ExtendedKeyManager
import javax.net.ssl.X509TrustManager
import javax.security.auth.x500.X500Principal

internal class LinkIdentity(deviceId: String) {
    private val alias = "kestrel-link-$deviceId"
    private val entry: KeyStore.PrivateKeyEntry

    init {
        val keyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        if (!keyStore.containsAlias(alias)) {
            val now = Calendar.getInstance()
            val start = (now.clone() as Calendar).apply { add(Calendar.DAY_OF_YEAR, -1) }
            val end = (now.clone() as Calendar).apply { add(Calendar.YEAR, 10) }
            KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, "AndroidKeyStore").apply {
                initialize(KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_SIGN or KeyProperties.PURPOSE_VERIFY)
                    .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
                    .setCertificateSubject(X500Principal("CN=$deviceId"))
                    .setCertificateNotBefore(start.time)
                    .setCertificateNotAfter(end.time)
                    .setDigests(KeyProperties.DIGEST_SHA256, KeyProperties.DIGEST_SHA384, KeyProperties.DIGEST_SHA512)
                    .build())
            }.generateKeyPair()
        }
        entry = keyStore.getEntry(alias, null) as KeyStore.PrivateKeyEntry
    }

    private val certificate get() = entry.certificate as X509Certificate
    val fingerprint get() = fingerprint(certificate)
    val pem get() = "-----BEGIN CERTIFICATE-----\n" +
        Base64.encodeToString(certificate.encoded, Base64.NO_WRAP).chunked(64).joinToString("\n") +
        "\n-----END CERTIFICATE-----\n"

    fun client(pin: String, mutual: Boolean): OkHttpClient {
        val trust = object : X509TrustManager {
            override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
            override fun checkClientTrusted(chain: Array<out X509Certificate>, authType: String) {
                throw CertificateException("Client certificates are not accepted in this role.")
            }
            override fun checkServerTrusted(chain: Array<out X509Certificate>, authType: String) {
                val leaf = chain.firstOrNull() ?: throw CertificateException("Missing laptop identity.")
                leaf.checkValidity()
                if (chain.size != 1 || !MessageDigest.isEqual(fingerprint(leaf).toByteArray(), pin.toByteArray())) {
                    throw CertificateException("Laptop certificate does not match the pairing pin.")
                }
            }
        }
        val context = SSLContext.getInstance("TLSv1.3")
        context.init(if (mutual) arrayOf(ClientKey()) else null, arrayOf(trust), null)
        return OkHttpClient.Builder()
            .sslSocketFactory(context.socketFactory, trust)
            .hostnameVerifier { _, session ->
                val leaf = runCatching { session.peerCertificates.single() as X509Certificate }.getOrNull()
                leaf != null && MessageDigest.isEqual(fingerprint(leaf).toByteArray(), pin.toByteArray())
            }
            .connectionSpecs(listOf(ConnectionSpec.Builder(ConnectionSpec.MODERN_TLS).tlsVersions(TlsVersion.TLS_1_3).build()))
            .proxy(Proxy.NO_PROXY)
            .followRedirects(false)
            .followSslRedirects(false)
            .connectTimeout(5, TimeUnit.SECONDS)
            .readTimeout(0, TimeUnit.SECONDS)
            .pingInterval(15, TimeUnit.SECONDS)
            .build()
    }

    private inner class ClientKey : X509ExtendedKeyManager() {
        override fun chooseClientAlias(keyType: Array<out String>?, issuers: Array<out java.security.Principal>?, socket: Socket?): String? =
            alias.takeIf { keyType?.any { it == "EC" || it.startsWith("EC_") } == true }

        override fun chooseEngineClientAlias(keyType: Array<out String>?, issuers: Array<out java.security.Principal>?, engine: SSLEngine?): String? =
            chooseClientAlias(keyType, issuers, null)

        override fun getClientAliases(keyType: String?, issuers: Array<out java.security.Principal>?): Array<String>? =
            if (keyType == "EC") arrayOf(alias) else null

        override fun getCertificateChain(requested: String?): Array<X509Certificate>? =
            if (requested == alias) arrayOf(certificate) else null

        override fun getPrivateKey(requested: String?): PrivateKey? =
            if (requested == alias) entry.privateKey else null

        override fun chooseServerAlias(keyType: String?, issuers: Array<out java.security.Principal>?, socket: Socket?) = null
        override fun getServerAliases(keyType: String?, issuers: Array<out java.security.Principal>?) = null
    }

    private companion object {
        fun fingerprint(certificate: X509Certificate): String =
            MessageDigest.getInstance("SHA-256").digest(certificate.encoded).joinToString("") { "%02x".format(it.toInt() and 0xff) }
    }
}
