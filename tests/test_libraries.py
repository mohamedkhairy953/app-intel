from app_intel.libraries import library_for


def test_recognises_well_known_libraries():
    assert library_for("androidx.core.app.NotificationCompat") == "AndroidX"
    assert library_for("kotlinx.coroutines.Job") == "Kotlin coroutines"
    assert library_for("okhttp3.OkHttpClient") == "OkHttp"
    assert library_for("com.google.firebase.messaging.FirebaseMessaging") == "Firebase"


def test_app_code_is_not_a_library():
    assert library_for("org.thoughtcrime.securesms.MainActivity") is None


def test_the_most_specific_prefix_wins():
    assert library_for("kotlin.collections.ArraysKt") == "Kotlin standard library"
    assert library_for("kotlinx.serialization.json.Json") == "Kotlin serialization"


def test_a_prefix_only_matches_whole_package_names():
    # `okio` is a library, but a package that merely starts with those letters is not.
    assert library_for("okio.Buffer") == "Okio"
    assert library_for("okiosk.Checkout") is None


def test_google_apps_are_not_swallowed_by_google_libraries():
    assert library_for("com.google.android.gms.common.api.Api") == "Google Play services"
    assert library_for("com.google.android.apps.maps.MainActivity") is None


def test_classes_without_a_package_are_app_code():
    assert library_for("Main") is None
