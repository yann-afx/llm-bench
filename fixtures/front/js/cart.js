$(function () {
    var $cart = $('#cart');

    function formatPrice(cents) {
        return (cents / 100).toFixed(2).replace('.', ',') + ' €';
    }

    function updateTotal() {
        var total = 0;
        $cart.find('tr.js-line').each(function () {
            var $line = $(this);
            var price = parseInt($line.data('price'), 10);
            var quantity = parseInt($line.find('.js-qty').val(), 10);
            total += price * quantity;
        });
        $('#cart-total').text(formatPrice(total));
    }

    $('.js-remove').on('click', function () {
        $(this).closest('tr.js-line').remove();
    });

    $('.js-qty').on('change', function () {
        updateTotal();
    });

    $('#add-line').on('click', function () {
        var $line = $(
            '<tr class="js-line" data-price="500">' +
            '<td>Article ajouté</td>' +
            '<td><input type="number" class="form-control js-qty" value="1" min="0"></td>' +
            '<td><button type="button" class="btn btn-sm btn-outline-danger js-remove">Retirer</button></td>' +
            '</tr>'
        );
        $cart.find('tbody').append($line);
        updateTotal();
    });

    updateTotal();
});
