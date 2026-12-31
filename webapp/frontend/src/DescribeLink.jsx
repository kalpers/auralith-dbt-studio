export default function DescribeLink({ id, name }) {
  return <a className="button" href={`#descriptions/${encodeURIComponent(id)}`} aria-label={`Describe ${name}`}>Describe</a>
}
