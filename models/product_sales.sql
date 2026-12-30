select
    sum(order_items.quantity) as total_quantity,
    products.category,
    products.product,
    count(*) as row_count
from {{ source('sales', 'order_items') }} as order_items
left join {{ source('sales', 'products') }} as products
    on order_items.product_id = products.id
group by 2, 3
