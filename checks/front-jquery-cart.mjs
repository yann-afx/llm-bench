import { readFileSync } from 'node:fs';
import { expect, finish, guard, req } from './_front.mjs';

const { JSDOM } = req('jsdom');
const jquery = req('jquery');

await guard('script execution', async () => {
    const dom = new JSDOM(readFileSync('cart.html', 'utf8').replace(/<script.*<\/script>/, ''),
        { runScripts: 'outside-only' });
    const { window } = dom;
    const $ = jquery(window);
    window.$ = window.jQuery = $;
    window.eval(readFileSync('js/cart.js', 'utf8'));
    await new Promise((resolve) => setTimeout(resolve, 20)); // lets $(function) run

    const total = () => $('#cart-total').text();
    expect('initial total', total() === '30,00 €');

    $('.js-qty').eq(0).val('3').trigger('change');
    expect('quantity change', total() === '40,00 €');

    $('#add-line').trigger('click');
    expect('line added', $('tr.js-line').length === 3 && total() === '45,00 €');

    $('tr.js-line').eq(2).find('.js-qty').val('4').trigger('change');
    expect('quantity on a line added later', total() === '60,00 €');

    $('tr.js-line').eq(2).find('.js-remove').trigger('click');
    expect('removal of a line added later', $('tr.js-line').length === 2);
    expect('total recomputed after removal', total() === '40,00 €');

    $('tr.js-line').eq(0).find('.js-remove').trigger('click');
    expect('removal of an original line', $('tr.js-line').length === 1 && total() === '10,00 €');

    $('.js-qty').eq(0).val('').trigger('change');
    expect('empty quantity counted as zero', total() === '0,00 €');
    $('.js-qty').eq(0).val('-3').trigger('change');
    expect('negative quantity counted as zero', total() === '0,00 €');
    $('.js-qty').eq(0).val('2').trigger('change');
    expect('back to a valid quantity', total() === '5,00 €');
});
finish();
