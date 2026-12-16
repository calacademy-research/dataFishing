/**
 * Eschmeyer's Catalog of Fishes (ECoF)
 *
 * The web form does not query Eschmeyer's Catalog. The catalog is read through
 * the California Academy of Sciences' ECoF Data API
 * (https://collections.calacademy.org/ecof/data/), which needs a personal key
 * sent in the X-API-Key header. A key cannot be kept private in a public web
 * page, the API does not read a key from the URL, and it does not answer
 * cross-origin requests from a browser. ECoF lookups are therefore made with
 * the Python version of dataFishing (--eschmeyer), using the user's own key in
 * ECOF_API_KEY.
 *
 * Selecting the card shows this notice in place of a results table. No request
 * is made.
 */

const ECOF_SIGNUP_URL = 'https://collections.calacademy.org/ecof/data/';

async function getEschmeyer(apiKey = 'eschmeyer') {
    const panel = document.getElementById('tabPanel-eschmeyer');
    if (!panel) {
        console.error('tabPanel-eschmeyer not found');
        return;
    }

    const notice = document.createElement('div');
    notice.className = 'bg-gray-200 border-l-4 border-gray-800 p-5 my-1 mx-1 rounded-lg shadow-sm';
    notice.innerHTML = `
        <div class="flex items-start">
            <div class="flex-shrink-0">
                <i class="fas fa-2x fa-info-circle text-black"></i>
            </div>
            <div class="ml-5">
                <p class="text-base font-semibold text-black mb-1">
                    Eschmeyer's Catalog of Fishes is not queried from this page.
                </p>
                <p class="text-black text-base leading-relaxed">
                    The catalog is read through the ECoF Data API of the California Academy of Sciences,
                    which needs a personal key. A key cannot be kept private in a web page, so ECoF lookups
                    are made with the Python version of dataFishing:
                    <code>dataFishing -i species.txt -o results --eschmeyer</code>,
                    with the key in the environment variable <code>ECOF_API_KEY</code> or in <code>apikeys.env</code>.
                </p>
                <p class="text-black text-base leading-relaxed mt-2">
                    Apply for a key at
                    <a class="underline" href="${ECOF_SIGNUP_URL}" target="_blank" rel="noopener">${ECOF_SIGNUP_URL}</a>.
                </p>
            </div>
        </div>
    `;
    panel.appendChild(notice);

    const apiProgressBar = document.getElementById(`progressBar-${apiKey}`);
    const apiProgressText = document.getElementById(`progressText-${apiKey}`);
    if (apiProgressBar) apiProgressBar.style.width = '100%';
    if (apiProgressText) apiProgressText.textContent = 'Python only';
}
