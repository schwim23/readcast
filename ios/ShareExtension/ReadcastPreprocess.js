// Safari runs this in the page you're sharing (NSExtensionJavaScriptPreprocessingFile).
// It hands Readcast the page as you see it: signed in to your own subscriptions, after
// any JavaScript ran. Nothing here sends data anywhere; the share extension receives it.
var ReadcastPreprocess = function () {};

ReadcastPreprocess.prototype = {
  run: function (args) {
    var html = "";
    try {
      html = document.documentElement.outerHTML;
      if (html.length > 7500000) html = "";  // too big to send; the server fetches the link instead
    } catch (e) { html = ""; }
    args.completionFunction({ url: document.URL, title: document.title, html: html });
  },
  finalize: function (args) {}
};

var ExtensionPreprocessingJS = new ReadcastPreprocess();
