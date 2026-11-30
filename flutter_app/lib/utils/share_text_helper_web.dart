import 'dart:html' as html;

Future<bool> shareText({
  required String title,
  required String text,
}) async {
  try {
    await html.window.navigator.share({
      'title': title,
      'text': text,
    });
    return true;
  } catch (e) {
    final msg = e.toString().toLowerCase();
    // Se l'utente ha annullato volontariamente il foglio di condivisione, non fare fallback
    if (msg.contains('abort')) {
      return true;
    }
    return false;
  }
}
